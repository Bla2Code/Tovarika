package com.tovarika.tech.auth.infrastructure.messaging;

import static org.assertj.core.api.Assertions.assertThat;

import com.sun.net.httpserver.HttpServer;
import com.tovarika.tech.auth.application.AuthenticationProperties;
import com.tovarika.tech.auth.infrastructure.messaging.PostboxMailConfiguration.Settings;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.boot.test.context.ConfigDataApplicationContextInitializer;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import software.amazon.awssdk.services.sesv2.SesV2Client;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

class PostboxMailConfigurationTest {

    @TempDir Path secrets;

    @EnableConfigurationProperties(AuthenticationProperties.class)
    static class TestConfiguration {}

    private final ApplicationContextRunner runner = new ApplicationContextRunner()
            .withInitializer(new ConfigDataApplicationContextInitializer())
            .withUserConfiguration(TestConfiguration.class, PostboxMailConfiguration.class,
                    PostboxMessageSender.class);

    private ApplicationContextRunner postbox() {
        return runner.withPropertyValues("spring.profiles.active=postbox",
                "spring.config.import=configtree:" + secrets + "/");
    }

    @Test
    void requiresBothStaticKeyFilesAndHttps() throws IOException {
        postbox().run(context -> assertThat(context.getStartupFailure())
                .hasRootCauseMessage("Missing or empty Postbox secret: postbox_access_key_id"));
        Files.writeString(secrets.resolve("postbox_access_key_id"), "<REDACTED_ID>");
        Files.writeString(secrets.resolve("postbox_secret_access_key"), " ");
        postbox().run(context -> assertThat(context.getStartupFailure())
                .hasRootCauseMessage("Missing or empty Postbox secret: postbox_secret_access_key"));
        Files.writeString(secrets.resolve("postbox_secret_access_key"), "<REDACTED_SECRET>");
        postbox().withPropertyValues("tovarika.postbox.endpoint=http://example.invalid")
                .run(context -> assertThat(context.getStartupFailure())
                        .hasRootCauseMessage("Postbox requires an HTTPS endpoint"));
    }

    private record Submission(boolean signed, JsonNode content) {}

    @Test
    @ExtendWith(OutputCaptureExtension.class)
    void submitsBothKindsOfMailWithSigV4AndRedactsProviderFailures(CapturedOutput output) throws IOException {
        Files.writeString(secrets.resolve("postbox_access_key_id"), "<REDACTED_ID>");
        Files.writeString(secrets.resolve("postbox_secret_access_key"), "<REDACTED_SECRET>");
        var submissions = new LinkedBlockingQueue<Submission>();
        var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v2/email/outbound-emails", exchange -> {
            try (exchange) {
                String auth = exchange.getRequestHeaders().getFirst("Authorization");
                boolean signed = exchange.getRequestMethod().equals("POST") && auth != null
                        && auth.startsWith("AWS4-HMAC-SHA256 Credential=<REDACTED_ID>/")
                        && auth.contains("/ru-central1/ses/aws4_request");
                var json = JsonMapper.builder().build().readTree(exchange.getRequestBody());
                submissions.add(new Submission(signed, json));
                boolean fail = json.at("/Content/Simple/Subject/Data").asString().startsWith("Reset");
                byte[] result = (fail ? "{\"message\":\"private-provider-detail\"}" : "{\"MessageId\":\"accepted\"}")
                        .getBytes(StandardCharsets.UTF_8);
                exchange.getResponseHeaders().set("Content-Type", "application/json");
                exchange.sendResponseHeaders(fail ? 503 : 200, result.length);
                exchange.getResponseBody().write(result);
            }
        });
        server.start();
        try {
            postbox().run(context -> {
                assertThat(context).hasNotFailed().hasSingleBean(PostboxMessageSender.class);
                var settings = context.getBean(Settings.class);
                assertThat(settings.endpoint()).isEqualTo(URI.create("https://postbox.cloud.yandex.net"));
                try (var client = PostboxMailConfiguration.clientBuilder(settings)
                        .endpointOverride(URI.create("http://127.0.0.1:" + server.getAddress().getPort())).build()) {
                    var executor = context.getBean("postboxExecutor", ThreadPoolTaskExecutor.class);
                    var sender = new PostboxMessageSender(client, executor,
                            context.getBean(AuthenticationProperties.class));
                    sender.sendEmailVerification("mail@example.invalid", "verification-placeholder");
                    var verification = submissions.poll(5, TimeUnit.SECONDS);
                    assertThat(verification).isNotNull();
                    assertThat(verification.signed()).isTrue();
                    var json = verification.content();
                    assertThat(json.path("FromEmailAddress").asString()).isEqualTo("no-reply@tovarika.com");
                    assertThat(json.at("/Destination/ToAddresses/0").asString()).isEqualTo("mail@example.invalid");
                    assertThat(json.at("/Content/Simple/Subject/Data").asString()).contains("Подтвердите email");
                    assertThat(json.at("/Content/Simple/Body/Text/Data").asString())
                            .contains("https://tovarika.com/auth/verify-email#token=verification-placeholder");
                    sender.sendPasswordReset("mail@example.invalid", "reset-placeholder");
                    var reset = submissions.poll(5, TimeUnit.SECONDS);
                    assertThat(reset).isNotNull();
                    assertThat(reset.signed()).isTrue();
                    assertThat(reset.content().at("/Content/Simple/Body/Text/Data").asString())
                            .contains("https://tovarika.com/auth/reset-password?token=reset-placeholder");
                    executor.shutdown();
                    assertThat(submissions).isEmpty();
                }
            });
            assertThat(output.getAll()).contains("Postbox accepted authentication email",
                            "Postbox submission failed status=503")
                    .doesNotContain("private-provider-detail", "mail@example.invalid", "verification-placeholder",
                            "reset-placeholder", "<REDACTED_ID>", "<REDACTED_SECRET>", "Signature=");
        } finally {
            server.stop(0);
        }
    }
}
