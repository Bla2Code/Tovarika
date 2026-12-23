package com.tovarika.tech.auth.application;

import com.tovarika.tech.auth.application.port.AuthenticationMessageSender;
import com.tovarika.tech.auth.application.port.AuthenticationStore;
import com.tovarika.tech.auth.application.port.OpaqueTokenService;
import com.tovarika.tech.auth.application.port.PasswordHasher;
import com.tovarika.tech.auth.domain.AuthIdentity;
import com.tovarika.tech.auth.domain.AuthProvider;
import com.tovarika.tech.auth.domain.EmailCredentials;
import com.tovarika.tech.auth.domain.OneTimeToken;
import com.tovarika.tech.auth.domain.EmailVerificationToken;
import com.tovarika.tech.auth.domain.UserAccount;
import com.tovarika.tech.auth.domain.UserStatus;
import com.tovarika.tech.auth.domain.UserView;
import java.time.Clock;
import java.time.Instant;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;

@Service
public class EmailAuthenticationService {

    private final AuthenticationStore store;
    private final PasswordHasher passwordHasher;
    private final PasswordPolicy passwordPolicy;
    private final OpaqueTokenService opaqueTokens;
    private final AuthenticationMessageSender messageSender;
    private final SessionService sessions;
    private final AuthenticationProperties properties;
    private final Clock clock;

    public EmailAuthenticationService(
            AuthenticationStore store,
            PasswordHasher passwordHasher,
            PasswordPolicy passwordPolicy,
            OpaqueTokenService opaqueTokens,
            AuthenticationMessageSender messageSender,
            SessionService sessions,
            AuthenticationProperties properties,
            Clock clock) {
        this.store = store;
        this.passwordHasher = passwordHasher;
        this.passwordPolicy = passwordPolicy;
        this.opaqueTokens = opaqueTokens;
        this.messageSender = messageSender;
        this.sessions = sessions;
        this.properties = properties;
        this.clock = clock;
    }

    @Transactional
    public UserView register(String email, String password, String displayName, String rawTrialToken) {
        return register(email, password, displayName, rawTrialToken, "/editor");
    }

    @Transactional
    public UserView register(String email, String password, String displayName, String rawTrialToken, String returnPath) {
        return register(email, password, displayName, rawTrialToken, returnPath, null);
    }

    @Transactional
    public UserView register(String email, String password, String displayName, String rawTrialToken,
            String returnPath, com.tovarika.tech.auth.domain.RegistrationGenerationIntent generationIntent) {
        String destination = validateVerificationReturnPath(returnPath);
        String normalizedEmail = EmailNormalizer.normalize(email);
        passwordPolicy.validate(password);
        if (store.findEmailCredentials(normalizedEmail).isPresent()) {
            throw AuthException.conflict(AuthErrorCode.EMAIL_ALREADY_REGISTERED, "Email is already registered");
        }
        Instant now = clock.instant();
        UserAccount user = new UserAccount(
                AuthenticationIds.userId(),
                normalizedEmail,
                false,
                normalizeDisplayName(displayName),
                null,
                UserStatus.PENDING_EMAIL_VERIFICATION,
                now,
                now);
        AuthIdentity identity = new AuthIdentity(
                AuthenticationIds.identityId(),
                user.id(),
                AuthProvider.EMAIL,
                normalizedEmail,
                passwordHasher.hash(password),
                now,
                now);
        try {
            store.createUserWithIdentity(user, identity);
        } catch (DataIntegrityViolationException conflict) {
            throw AuthException.conflict(AuthErrorCode.EMAIL_ALREADY_REGISTERED, "Email is already registered");
        }
        if (rawTrialToken != null) {
            if (rawTrialToken.isBlank() || !store.convertTrial(opaqueTokens.hash(rawTrialToken), user.id(), now)) {
                throw AuthException.unauthorized(AuthErrorCode.TRIAL_SESSION_NOT_FOUND,
                        "Trial session is missing, invalid, expired or converted");
            }
        } else {
            store.initializeBilling(user.id());
        }
        if (generationIntent != null && (!java.net.URI.create(destination).getPath().equals(
                    "/projects/" + generationIntent.projectId() + "/editor")
                || generationIntent.idempotencyKey() == null || !generationIntent.idempotencyKey().matches("^[A-Za-z0-9_-]{8,128}$")
                || generationIntent.dataJson() == null || generationIntent.dataJson().isBlank()
                || !store.ownsRegistrationProject(generationIntent.projectId(), user.id()))) {
            throw AuthException.unprocessable("Invalid registration generation context");
        }
        issueEmailVerification(user, identity.id(), destination, generationIntent);
        return new UserView(user, java.util.Set.of(AuthProvider.EMAIL));
    }

    @Transactional
    public SessionGrant login(String email, String password, RequestMetadata metadata) {
        return login(email, password, metadata, null);
    }

    @Transactional
    public SessionGrant login(String email, String password, RequestMetadata metadata, String rawTrialToken) {
        String normalizedEmail = EmailNormalizer.normalize(email);
        EmailCredentials credentials = store.findEmailCredentials(normalizedEmail).orElse(null);
        if (credentials == null) {
            passwordHasher.performDummyVerification(password);
            throw invalidCredentials();
        }
        if (!passwordHasher.matches(password, credentials.identity().passwordHash())) {
            throw invalidCredentials();
        }
        if (credentials.user().status() == UserStatus.PENDING_EMAIL_VERIFICATION) {
            throw AuthException.forbidden(AuthErrorCode.EMAIL_VERIFICATION_REQUIRED, "Confirm your email to continue");
        }
        if (!credentials.user().isActive()) {
            throw invalidCredentials();
        }
        if (rawTrialToken != null && !rawTrialToken.isBlank()) {
            // Convert only after credentials are verified, before acquiring ordinary billing locks.
            store.convertTrial(opaqueTokens.hash(rawTrialToken), credentials.user().id(), clock.instant());
        }
        store.initializeBilling(credentials.user().id());
        return sessions.create(credentials.user(), metadata);
    }

    @Transactional
    public void requestEmailVerification(String email) {
        var identity = store.findIdentity(AuthProvider.EMAIL, EmailNormalizer.normalize(email)).orElse(null);
        if (identity == null) return;
        var user = store.lockEmailVerificationUser(identity.userId()).orElse(null);
        if (user == null || user.status() != UserStatus.PENDING_EMAIL_VERIFICATION) return;
        issueEmailVerification(user, identity.id(), store.emailVerificationReturnPath(user.id()), store.emailVerificationGenerationIntent(user.id()));
    }

    @Transactional
    public EmailVerificationCompletion confirmEmailVerification(String rawToken, String password, RequestMetadata metadata) {
        String hash = opaqueTokens.hash(rawToken);
        var first = store.findEmailVerificationToken(hash).orElseThrow(this::invalidVerification);
        var user = store.lockEmailVerificationUser(first.token().userId()).orElseThrow(this::invalidVerification);
        var verification = store.findEmailVerificationToken(hash).orElseThrow(this::invalidVerification);
        var token = verification.token();
        if (verification.revokedAt() != null || (user.status() != UserStatus.PENDING_EMAIL_VERIFICATION && !user.isActive())) {
            throw invalidVerification();
        }
        if (token.consumedAt() == null && !token.isUsableAt(clock.instant())) throw invalidVerification();
        var credentials = store.findEmailCredentials(user.email()).orElseThrow(this::invalidVerification);
        if (!credentials.identity().id().equals(token.identityId())
                || !passwordHasher.matches(password, credentials.identity().passwordHash())) throw invalidCredentials();
        Instant now = clock.instant();
        if (user.status() == UserStatus.PENDING_EMAIL_VERIFICATION) {
            if (!store.consumeEmailVerificationToken(token.id(), now)) throw invalidVerification();
            store.activateEmailUser(user.id(), now);
            user = new UserAccount(user.id(), user.email(), true, user.displayName(), user.avatarUrl(),
                    UserStatus.ACTIVE, user.createdAt(), now);
        } else if (token.consumedAt() == null || !user.emailVerified()) {
            throw invalidVerification();
        }
        store.initializeBilling(user.id());
        return new EmailVerificationCompletion(sessions.create(user, metadata), verification.returnPath(), verification.generationIntent());
    }

    private void issueEmailVerification(UserAccount user, String identityId, String returnPath,
            com.tovarika.tech.auth.domain.RegistrationGenerationIntent generationIntent) {
        // Serialize resend/confirmation by user. Ownership conversion remains part of registration.
        store.lockEmailVerificationUser(user.id()).orElseThrow(this::invalidVerification);
        Instant now = clock.instant();
        String rawToken = opaqueTokens.generate();
        store.revokeEmailVerificationTokens(user.id(), now);
        store.createEmailVerificationToken(new EmailVerificationToken(
                new OneTimeToken(AuthenticationIds.tokenId(), user.id(), identityId, opaqueTokens.hash(rawToken),
                        now, now.plus(properties.token().emailVerificationTtl()), null), returnPath, null, generationIntent));
        sendAfterCommit(() -> messageSender.sendEmailVerification(user.email(), rawToken));
    }

    private void sendAfterCommit(Runnable send) {
        TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
            @Override public void afterCommit() { send.run(); }
        });
    }

    private AuthException invalidVerification() {
        return AuthException.unauthorized(AuthErrorCode.EMAIL_VERIFICATION_TOKEN_INVALID, "Email verification link is invalid or expired");
    }

    private String validateVerificationReturnPath(String value) {
        String path = value == null ? "/editor" : value;
        if (path.length() > 1000 || !path.matches("^/(?!/)[A-Za-z0-9/_?&=.%~-]*$")) {
            throw AuthException.unprocessable("Invalid return path");
        }
        String decoded;
        try { decoded = java.net.URI.create(path).getPath(); }
        catch (IllegalArgumentException invalid) { throw AuthException.unprocessable("Invalid return path"); }
        if (decoded == null || !decoded.matches("^/(?!/)[A-Za-z0-9/_~.-]*$") || decoded.contains("..")
                || properties.mail().allowedReturnPathPrefixes().stream().noneMatch(
                    prefix -> path.equals(prefix) || path.startsWith(prefix + "/") || path.startsWith(prefix + "?"))) {
            throw AuthException.unprocessable("Invalid return path");
        }
        return path;
    }

    @Transactional
    public void requestPasswordReset(String email) {
        store.findEmailCredentials(EmailNormalizer.normalize(email))
                .filter(credentials -> credentials.user().isActive()
                        || credentials.user().status() == UserStatus.PENDING_EMAIL_VERIFICATION)
                .ifPresent(this::issuePasswordReset);
    }

    @Transactional
    public void confirmPasswordReset(String rawToken, String newPassword) {
        Instant now = clock.instant();
        OneTimeToken token = store.lockPasswordResetToken(opaqueTokens.hash(rawToken))
                .orElseThrow(() -> AuthException.unauthorized(
                        AuthErrorCode.PASSWORD_RESET_TOKEN_INVALID, "Password reset token is invalid"));
        if (!token.isUsableAt(now)) {
            throw AuthException.unauthorized(
                    AuthErrorCode.PASSWORD_RESET_TOKEN_INVALID, "Password reset token is invalid");
        }
        passwordPolicy.validate(newPassword);
        if (!store.consumePasswordResetToken(token.id(), now)) {
            throw AuthException.unauthorized(
                    AuthErrorCode.PASSWORD_RESET_TOKEN_INVALID, "Password reset token is invalid");
        }
        store.updatePassword(token.identityId(), passwordHasher.hash(newPassword), now);
        store.revokeAllUserSessions(token.userId(), now);
    }

    @Transactional(noRollbackFor = RefreshReuseDetectedException.class)
    public SessionGrant changePassword(
            String userId,
            String accessSessionId,
            String rawRefreshToken,
            String currentPassword,
            String newPassword,
            RequestMetadata metadata) {
        EmailCredentials credentials = store.findUserById(userId)
                .flatMap(user -> store.findEmailCredentials(user.email()))
                .filter(found -> found.user().id().equals(userId))
                .orElseThrow(this::invalidCredentials);
        if (!passwordHasher.matches(currentPassword, credentials.identity().passwordHash())) {
            throw invalidCredentials();
        }
        passwordPolicy.validate(newPassword);
        SessionGrant grant = sessions.rotateCurrent(userId, accessSessionId, rawRefreshToken, metadata);
        Instant now = clock.instant();
        store.updatePassword(credentials.identity().id(), passwordHasher.hash(newPassword), now);
        store.revokeAllUserSessionsExcept(userId, accessSessionId, now);
        return grant;
    }

    private void issuePasswordReset(EmailCredentials credentials) {
        Instant now = clock.instant();
        String rawToken = opaqueTokens.generate();
        store.revokePasswordResetTokens(credentials.identity().id(), now);
        store.createPasswordResetToken(new OneTimeToken(
                AuthenticationIds.tokenId(),
                credentials.user().id(),
                credentials.identity().id(),
                opaqueTokens.hash(rawToken),
                now,
                now.plus(properties.token().passwordResetTtl()),
                null));
        String email = credentials.user().email();
        sendAfterCommit(() -> messageSender.sendPasswordReset(email, rawToken));
    }

    private AuthException invalidCredentials() {
        return AuthException.unauthorized(AuthErrorCode.INVALID_CREDENTIALS, "Invalid email or password");
    }

    private String normalizeDisplayName(String displayName) {
        if (displayName == null) {
            return null;
        }
        String normalized = displayName.strip();
        if (normalized.isEmpty()) {
            throw AuthException.unprocessable("Display name must not be blank");
        }
        return normalized;
    }
}
