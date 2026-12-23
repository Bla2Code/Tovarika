package com.tovarika.tech.auth.infrastructure.messaging;

import com.tovarika.tech.auth.application.AuthenticationProperties;
import com.tovarika.tech.auth.application.port.AuthenticationMessageSender;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.Executor;
import java.util.concurrent.RejectedExecutionException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;
import org.springframework.web.util.UriComponentsBuilder;
import software.amazon.awssdk.core.exception.SdkServiceException;
import software.amazon.awssdk.services.sesv2.SesV2Client;
import software.amazon.awssdk.services.sesv2.model.Content;

@Component
@Profile("postbox")
class PostboxMessageSender implements AuthenticationMessageSender {

    private static final Logger log = LoggerFactory.getLogger(PostboxMessageSender.class);
    private final SesV2Client client;
    private final Executor executor;
    private final AuthenticationProperties.Mail mail;

    PostboxMessageSender(SesV2Client client, @Qualifier("postboxExecutor") Executor executor,
                         AuthenticationProperties properties) {
        this.mail = properties.mail();
        this.client = client;
        this.executor = executor;
    }

    @Override
    public void sendEmailVerification(String email, String rawToken) {
        URI link = UriComponentsBuilder.fromUri(mail.uiBaseUri())
                .path("/auth/verify-email").fragment("token=" + rawToken).build().encode().toUri();
        send(email, "Подтвердите email в Товарике",
                "Подтвердите email и продолжите работу с вашим проектом: " + link
                + "\nСсылка действует 30 минут. Если вы не регистрировались, проигнорируйте письмо.");
    }

    @Override
    public void sendPasswordReset(String email, String rawToken) {
        URI link = UriComponentsBuilder.fromUri(mail.uiBaseUri())
                .path("/auth/reset-password")
                .queryParam("token", rawToken)
                .build()
                .encode()
                .toUri();
        send(email, "Reset your Tovarika password", "Open this link to reset your password: " + link);
    }

    private void send(String email, String subject, String body) {
        try {
            executor.execute(() -> submit(email, subject, body));
        } catch (RejectedExecutionException rejected) {
            log.error("Postbox submission rejected by mail executor");
        }
    }

    private void submit(String to, String subject, String body) {
        try {
            client.sendEmail(request -> request.fromEmailAddress(mail.from())
                    .destination(destination -> destination.toAddresses(to))
                    .content(content -> content.simple(message -> message.subject(text(subject))
                            .body(parts -> parts.text(text(body))))));
            log.info("Postbox accepted authentication email");
        } catch (SdkServiceException failure) {
            // Service responses and exception messages may contain addresses or the email itself.
            log.error("Postbox submission failed status={} type={}", failure.statusCode(),
                    failure.getClass().getSimpleName());
        } catch (RuntimeException failure) {
            log.error("Postbox submission failed type={}", failure.getClass().getSimpleName());
        }
    }

    private static Content text(String value) {
        return Content.builder().charset(StandardCharsets.UTF_8.name()).data(value).build();
    }
}
