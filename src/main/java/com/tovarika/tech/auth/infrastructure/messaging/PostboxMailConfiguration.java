package com.tovarika.tech.auth.infrastructure.messaging;

import org.springframework.boot.mail.autoconfigure.MailProperties;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.Profile;

@Configuration(proxyBeanMethods = false)
@Profile("postbox")
public class PostboxMailConfiguration {

    public PostboxMailConfiguration(MailProperties properties) {
        requireCredential("smtp_username", properties.getUsername());
        requireCredential("smtp_password", properties.getPassword());
    }

    private static void requireCredential(String secretId, String value) {
        if (value == null || value.isBlank()) {
            throw new IllegalStateException("Missing or empty Postbox secret: " + secretId);
        }
    }
}
