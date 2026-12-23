package com.tovarika.tech.auth;

import com.tovarika.tech.auth.application.port.AuthenticationMessageSender;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import org.springframework.context.annotation.Profile;
import org.springframework.stereotype.Component;

@Component
@Profile("test")
final class CapturingMessageSender implements AuthenticationMessageSender {

    private final Map<String, String> verifications = new ConcurrentHashMap<>();
    private final Map<String, String> resets = new ConcurrentHashMap<>();

    @Override
    public void sendEmailVerification(String email, String rawToken) {
        verifications.put(email, rawToken);
    }

    @Override
    public void sendPasswordReset(String email, String rawToken) {
        resets.put(email, rawToken);
    }

    String verificationToken(String email) { return verifications.get(email); }
    String resetToken(String email) { return resets.get(email); }

    void clear() {
        verifications.clear();
        resets.clear();
    }
}
