package com.tovarika.tech.auth.api;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.tovarika.api.publicapi.model.EmailVerificationResultDto;
import com.tovarika.api.publicapi.model.GenerateCardRequestDto;
import org.springframework.boot.jackson.autoconfigure.JsonMapperBuilderCustomizer;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration(proxyBeanMethods = false)
public class EmailVerificationJsonConfiguration {
    @Bean
    JsonMapperBuilderCustomizer verificationOptionalFields() {
        return builder -> builder.addMixIn(EmailVerificationResultDto.class, OptionalFields.class)
                .addMixIn(GenerateCardRequestDto.class, OptionalFields.class);
    }

    @JsonInclude(JsonInclude.Include.NON_NULL)
    abstract static class OptionalFields {}
}
