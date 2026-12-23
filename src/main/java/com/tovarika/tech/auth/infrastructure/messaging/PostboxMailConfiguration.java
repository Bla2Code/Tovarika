package com.tovarika.tech.auth.infrastructure.messaging;

import java.net.URI;
import java.time.Duration;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.context.annotation.DependsOn;
import org.springframework.context.annotation.Profile;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import software.amazon.awssdk.auth.credentials.AwsBasicCredentials;
import software.amazon.awssdk.auth.credentials.StaticCredentialsProvider;
import software.amazon.awssdk.http.urlconnection.UrlConnectionHttpClient;
import software.amazon.awssdk.regions.Region;
import software.amazon.awssdk.retries.StandardRetryStrategy;
import software.amazon.awssdk.services.sesv2.SesV2Client;
import software.amazon.awssdk.services.sesv2.SesV2ClientBuilder;

@Configuration(proxyBeanMethods = false)
@Profile("postbox")
@EnableConfigurationProperties(PostboxMailConfiguration.Settings.class)
public class PostboxMailConfiguration {

    @ConfigurationProperties("tovarika.postbox")
    record Settings(URI endpoint, String region, String accessKeyId, String secretAccessKey,
                    Duration connectTimeout, Duration callTimeout, int workers, int queueCapacity) {
        Settings {
            requireCredential("postbox_access_key_id", accessKeyId);
            requireCredential("postbox_secret_access_key", secretAccessKey);
            if (!"https".equalsIgnoreCase(endpoint.getScheme()) || endpoint.getHost() == null
                    || endpoint.getUserInfo() != null) {
                throw new IllegalStateException("Postbox requires an HTTPS endpoint");
            }
        }

        @Override public String toString() { return "Postbox settings [redacted]"; }
    }

    private static void requireCredential(String secretId, String value) {
        if (value == null || value.isBlank()) {
            throw new IllegalStateException("Missing or empty Postbox secret: " + secretId);
        }
    }

    @Bean
    SesV2Client postboxClient(Settings settings) {
        return clientBuilder(settings).build();
    }

    static SesV2ClientBuilder clientBuilder(Settings settings) {
        return SesV2Client.builder()
                .endpointOverride(settings.endpoint())
                .region(Region.of(settings.region()))
                .credentialsProvider(StaticCredentialsProvider.create(
                        AwsBasicCredentials.create(settings.accessKeyId(), settings.secretAccessKey())))
                .httpClientBuilder(UrlConnectionHttpClient.builder()
                        .connectionTimeout(settings.connectTimeout())
                        .socketTimeout(settings.callTimeout()))
                // SendEmail has no idempotency key. A timeout may follow a successful submission.
                .overrideConfiguration(config -> config.apiCallTimeout(settings.callTimeout())
                        .retryStrategy(StandardRetryStrategy.builder().maxAttempts(1).build()));
    }

    @Bean(defaultCandidate = false)
    @DependsOn("postboxClient")
    ThreadPoolTaskExecutor postboxExecutor(Settings settings) {
        // Drain pending sends before Spring closes the client.
        var executor = new ThreadPoolTaskExecutor();
        executor.setThreadNamePrefix("postbox-");
        executor.setCorePoolSize(settings.workers());
        executor.setMaxPoolSize(settings.workers());
        executor.setQueueCapacity(settings.queueCapacity());
        executor.setWaitForTasksToCompleteOnShutdown(true);
        executor.setAwaitTerminationSeconds((int) settings.callTimeout().toSeconds() + 1);
        return executor;
    }
}
