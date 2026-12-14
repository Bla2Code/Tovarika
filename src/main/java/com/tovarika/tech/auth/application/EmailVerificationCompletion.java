package com.tovarika.tech.auth.application;

public record EmailVerificationCompletion(SessionGrant session, String returnPath, com.tovarika.tech.auth.domain.RegistrationGenerationIntent generationIntent) {}
