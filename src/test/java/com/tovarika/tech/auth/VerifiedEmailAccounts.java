package com.tovarika.tech.auth;

import com.tovarika.tech.auth.application.EmailAuthenticationService;
import com.tovarika.tech.auth.application.RequestMetadata;
import com.tovarika.tech.auth.domain.UserView;
import org.springframework.jdbc.core.JdbcTemplate;

/** Existing-account fixtures for tests unrelated to the email verification lifecycle. */
final class VerifiedEmailAccounts {
    private VerifiedEmailAccounts() {}

    static UserView register(EmailAuthenticationService auth, JdbcTemplate jdbc,
            String email, String password, String displayName, String trialToken) {
        var registered = auth.register(email, password, displayName, trialToken);
        jdbc.update("update users set email_verified=true,status='ACTIVE' where id=?", registered.user().id());
        // Initialize the same existing-account wallet, without leaving an extra fixture session.
        var grant = auth.login(email, password, new RequestMetadata("Fixture Browser", "192.0.2.xxx"));
        jdbc.update("delete from auth_sessions where id=?", grant.sessionId());
        return grant.user();
    }
}
