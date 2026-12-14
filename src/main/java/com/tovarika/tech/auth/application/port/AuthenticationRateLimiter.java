package com.tovarika.tech.auth.application.port;

import com.tovarika.tech.auth.application.AuthenticationProperties;

public interface AuthenticationRateLimiter {

    void check(Scope scope, String subject, AuthenticationProperties.RateLimit.Rule rule);

    enum Scope {
        PRODUCT_ANALYSIS,
        PRODUCT_UPLOAD,
        TRIAL_CREATE,
        LOGIN,
        REGISTER,
        EMAIL_VERIFICATION_REQUEST,
        EMAIL_VERIFICATION_CONFIRM,
        PASSWORD_RESET,
        OAUTH_START,
        OAUTH_CALLBACK,
        REFRESH
    }
}
