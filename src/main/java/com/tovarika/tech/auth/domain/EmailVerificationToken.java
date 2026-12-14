package com.tovarika.tech.auth.domain;

import java.time.Instant;

public record EmailVerificationToken(OneTimeToken token, String returnPath, Instant revokedAt, RegistrationGenerationIntent generationIntent) {}
