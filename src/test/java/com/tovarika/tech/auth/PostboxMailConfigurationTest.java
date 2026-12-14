package com.tovarika.tech.auth;

import static org.assertj.core.api.Assertions.assertThat;

import com.tovarika.tech.auth.infrastructure.messaging.PostboxMailConfiguration;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.boot.autoconfigure.AutoConfigurations;
import org.springframework.boot.mail.autoconfigure.MailSenderAutoConfiguration;
import org.springframework.boot.test.context.ConfigDataApplicationContextInitializer;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.mail.javamail.JavaMailSenderImpl;

class PostboxMailConfigurationTest {

    @TempDir
    Path secrets;

    private final ApplicationContextRunner runner = new ApplicationContextRunner()
            .withInitializer(new ConfigDataApplicationContextInitializer())
            .withConfiguration(AutoConfigurations.of(MailSenderAutoConfiguration.class))
            .withUserConfiguration(PostboxMailConfiguration.class);

    @Test
    void postboxLoadsFileCredentialsAndRequiresEncryptedSmtpWithoutConnecting() throws IOException {
        Files.writeString(secrets.resolve("smtp_username"), "<REDACTED_SMTP_USERNAME>");
        Files.writeString(secrets.resolve("smtp_password"), "<REDACTED_SMTP_PASSWORD>");
        runner.withPropertyValues(
                        "spring.profiles.active=postbox",
                        "spring.config.import=configtree:" + secrets + "/")
                .run(context -> {
                    assertThat(context).hasNotFailed();
                    var mail = context.getBean(JavaMailSenderImpl.class);
                    assertThat(mail.getHost()).isEqualTo("postbox.cloud.yandex.net");
                    assertThat(mail.getPort()).isEqualTo(587);
                    assertThat("<REDACTED_SMTP_USERNAME>".equals(mail.getUsername())).isTrue();
                    assertThat("<REDACTED_SMTP_PASSWORD>".equals(mail.getPassword())).isTrue();
                    assertThat(mail.getJavaMailProperties())
                            .containsEntry("mail.smtp.auth", "true")
                            .containsEntry("mail.smtp.starttls.required", "true")
                            .containsEntry("mail.smtp.ssl.checkserveridentity", "true")
                            .containsEntry("mail.smtp.connectiontimeout", "5000")
                            .containsEntry("mail.smtp.timeout", "10000")
                            .containsEntry("mail.smtp.writetimeout", "10000");
                    assertThat(context.getEnvironment().getProperty("tovarika.security.mail.from"))
                            .isEqualTo("no-reply@tovarika.com");
                    assertThat(context.getEnvironment().getProperty("tovarika.security.mail.ui-base-uri"))
                            .isEqualTo("https://tovarika.com");
                });
    }

    @Test
    void postboxDoesNotStartWithoutItsFileCredentials() {
        runner.withPropertyValues(
                        "spring.profiles.active=postbox",
                        "spring.config.import=configtree:" + secrets + "/")
                .run(context -> assertThat(context).hasFailed());
    }

    @Test
    void postboxDoesNotStartWithAnEmptyPasswordFile() throws IOException {
        Files.writeString(secrets.resolve("smtp_username"), "<REDACTED_SMTP_USERNAME>");
        Files.writeString(secrets.resolve("smtp_password"), "");
        runner.withPropertyValues(
                        "spring.profiles.active=postbox",
                        "spring.config.import=configtree:" + secrets + "/")
                .run(context -> {
                    assertThat(context).hasFailed();
                    assertThat(context.getStartupFailure()).hasRootCauseMessage(
                            "Missing or empty Postbox secret: smtp_password");
                });
    }

    @Test
    void localSmtpDoesNotRequirePostboxFiles() {
        runner.withPropertyValues("SMTP_HOST=localhost", "SMTP_PORT=1025", "SMTP_STARTTLS=false")
                .run(context -> {
                    assertThat(context).hasNotFailed();
                    var mail = context.getBean(JavaMailSenderImpl.class);
                    assertThat(mail.getHost()).isEqualTo("localhost");
                    assertThat(mail.getPort()).isEqualTo(1025);
                    assertThat(mail.getJavaMailProperties()).containsEntry("mail.smtp.starttls.enable", "false");
                });
    }
}
