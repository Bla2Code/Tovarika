package com.tovarika.tech.auth.domain;

/** Reviewed command snapshot; execution still goes through the normal Cards API. */
public record RegistrationGenerationIntent(String projectId, String idempotencyKey, String dataJson) {}
