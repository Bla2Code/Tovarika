package com.tovarika.tech.auth.infrastructure.persistence;

import com.tovarika.tech.billing.domain.Billing.Owner;
import com.tovarika.tech.billing.application.BillingService;
import com.tovarika.tech.auth.application.port.AuthenticationStore;
import com.tovarika.tech.auth.domain.AuthIdentity;
import com.tovarika.tech.auth.domain.AuthProvider;
import com.tovarika.tech.auth.domain.AuthenticationSession;
import com.tovarika.tech.auth.domain.EmailCredentials;
import com.tovarika.tech.auth.domain.OAuthAttempt;
import com.tovarika.tech.auth.domain.OneTimeToken;
import com.tovarika.tech.auth.domain.EmailVerificationToken;
import com.tovarika.tech.auth.domain.RefreshContext;
import com.tovarika.tech.auth.domain.RefreshCredential;
import com.tovarika.tech.auth.domain.UserAccount;
import com.tovarika.tech.auth.domain.UserStatus;
import java.net.URI;
import java.time.Instant;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import org.springframework.stereotype.Repository;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Transactional;

@Repository
public class JpaAuthenticationStore implements AuthenticationStore {

    private static final tools.jackson.databind.ObjectMapper verificationJson = new tools.jackson.databind.ObjectMapper();

    private final UserJpaRepository users;
    private final AuthIdentityJpaRepository identities;
    private final AuthSessionJpaRepository sessions;
    private final RefreshTokenJpaRepository refreshTokens;
    private final PasswordResetTokenJpaRepository resetTokens;
    private final OAuthAttemptJpaRepository oauthAttempts;
    private final TrialSessionJpaRepository trialSessions;
    private final JdbcTemplate jdbc;
    private final BillingService billing;

    public JpaAuthenticationStore(
            UserJpaRepository users,
            AuthIdentityJpaRepository identities,
            AuthSessionJpaRepository sessions,
            RefreshTokenJpaRepository refreshTokens,
            PasswordResetTokenJpaRepository resetTokens,
            OAuthAttemptJpaRepository oauthAttempts,
            TrialSessionJpaRepository trialSessions,
            JdbcTemplate jdbc,
            BillingService billing) {
        this.users = users;
        this.identities = identities;
        this.sessions = sessions;
        this.refreshTokens = refreshTokens;
        this.resetTokens = resetTokens;
        this.oauthAttempts = oauthAttempts;
        this.trialSessions = trialSessions;
        this.jdbc = jdbc;
        this.billing = billing;
    }

    @Override
    public Optional<UserAccount> findUserById(String userId) {
        return users.findById(userId).map(this::toDomain);
    }

    @Override
    public Optional<EmailCredentials> findEmailCredentials(String normalizedEmail) {
        return identities.findWithUser(AuthProvider.EMAIL, normalizedEmail)
                .map(entity -> new EmailCredentials(toDomain(entity.user), toDomain(entity)));
    }

    @Override
    public Optional<AuthIdentity> findIdentity(AuthProvider provider, String providerUserId) {
        return identities.findWithUser(provider, providerUserId).map(this::toDomain);
    }

    @Override
    public Set<AuthProvider> findProviders(String userId) {
        return new LinkedHashSet<>(identities.findProviders(userId));
    }

    @Override
    public void createUserWithIdentity(UserAccount user, AuthIdentity identity) {
        UserEntity userEntity = toEntity(user);
        users.save(userEntity);
        identities.save(toEntity(identity, userEntity));
        users.flush();
        jdbc.update("insert into registration_onboarding(user_id,email) values(?,?)", user.id(), user.email());
    }

    @Override
    public void createIdentity(AuthIdentity identity) {
        identities.save(toEntity(identity, users.getReferenceById(identity.userId())));
    }

    @Override
    public void updateUserProfile(String userId, String displayName, Instant now) {
        UserEntity user = users.getReferenceById(userId);
        user.displayName = displayName;
        user.updatedAt = now;
    }

    @Override
    public void updatePassword(String identityId, String passwordHash, Instant now) {
        AuthIdentityEntity identity = identities.getReferenceById(identityId);
        identity.passwordHash = passwordHash;
        identity.updatedAt = now;
    }

    @Override
    public void revokePasswordResetTokens(String identityId, Instant now) {
        resetTokens.revokeActive(identityId, now);
    }

    @Override
    public void createPasswordResetToken(OneTimeToken token) {
        PasswordResetTokenEntity entity = new PasswordResetTokenEntity();
        entity.id = token.id();
        entity.identity = identities.getReferenceById(token.identityId());
        entity.user = users.getReferenceById(token.userId());
        entity.tokenHash = token.tokenHash();
        entity.createdAt = token.createdAt();
        entity.expiresAt = token.expiresAt();
        entity.consumedAt = token.consumedAt();
        resetTokens.save(entity);
    }

    @Override
    public Optional<OneTimeToken> lockPasswordResetToken(String tokenHash) {
        return resetTokens.lockByHash(tokenHash).map(entity -> new OneTimeToken(
                entity.id,
                entity.user.id,
                entity.identity.id,
                entity.tokenHash,
                entity.createdAt,
                entity.expiresAt,
                entity.consumedAt));
    }

    @Override
    public boolean consumePasswordResetToken(String tokenId, Instant now) {
        return resetTokens.consume(tokenId, now) == 1;
    }

    @Override
    public Optional<UserAccount> lockEmailVerificationUser(String userId) {
        users.flush();
        return jdbc.query("select * from users where id=? for update", (rs, row) -> new UserAccount(
                rs.getString("id"), rs.getString("email"), rs.getBoolean("email_verified"),
                rs.getString("display_name"), rs.getString("avatar_url") == null ? null : URI.create(rs.getString("avatar_url")),
                UserStatus.valueOf(rs.getString("status")),
                rs.getTimestamp("created_at").toInstant(), rs.getTimestamp("updated_at").toInstant()), userId)
                .stream().findFirst();
    }

    @Override
    public Optional<EmailVerificationToken> findEmailVerificationToken(String hash) {
        return jdbc.query("select * from email_verification_tokens where token_hash=?", (rs, row) ->
                new EmailVerificationToken(new OneTimeToken(
                    rs.getString("id"), rs.getString("user_id"), rs.getString("identity_id"), rs.getString("token_hash"),
                    rs.getTimestamp("created_at").toInstant(), rs.getTimestamp("expires_at").toInstant(),
                    rs.getTimestamp("consumed_at") == null ? null : rs.getTimestamp("consumed_at").toInstant()),
                    rs.getString("return_path"), rs.getTimestamp("revoked_at") == null ? null : rs.getTimestamp("revoked_at").toInstant(), readGenerationIntent(rs.getString("generation_intent"))), hash).stream().findFirst();
    }

    @Override
    public String emailVerificationReturnPath(String userId) {
        return jdbc.query("select return_path from email_verification_tokens where user_id=? order by created_at desc,id desc limit 1",
                (rs, row) -> rs.getString(1), userId).stream().findFirst().orElse("/editor");
    }

    @Override
    public com.tovarika.tech.auth.domain.RegistrationGenerationIntent emailVerificationGenerationIntent(String userId) {
        var rows = jdbc.queryForList("select generation_intent from email_verification_tokens where user_id=? order by created_at desc,id desc limit 1", String.class, userId);
        return rows.isEmpty() ? null : readGenerationIntent(rows.getFirst());
    }

    @Override
    public boolean ownsRegistrationProject(String projectId, String userId) {
        return Boolean.TRUE.equals(jdbc.queryForObject("""
                select exists(select 1 from projects j join products p on p.id=j.product_id
                    where j.id=? and p.owner_user_id=?)
                """, Boolean.class, projectId, userId));
    }

    private com.tovarika.tech.auth.domain.RegistrationGenerationIntent readGenerationIntent(String json) {
        return json == null ? null : verificationJson.readValue(json, com.tovarika.tech.auth.domain.RegistrationGenerationIntent.class);
    }

    @Override
    public void createEmailVerificationToken(EmailVerificationToken verification) {
        OneTimeToken token = verification.token();
        jdbc.update("""
                insert into email_verification_tokens(id,user_id,identity_id,token_hash,created_at,expires_at,return_path,generation_intent)
                values(?,?,?,?,?,?,?,?)
                """, token.id(), token.userId(), token.identityId(), token.tokenHash(),
                java.sql.Timestamp.from(token.createdAt()), java.sql.Timestamp.from(token.expiresAt()), verification.returnPath(),
                verification.generationIntent() == null ? null : verificationJson.writeValueAsString(verification.generationIntent()));
    }

    @Override
    public void revokeEmailVerificationTokens(String userId, Instant now) {
        jdbc.update("update email_verification_tokens set revoked_at=? where user_id=? and consumed_at is null and revoked_at is null",
                java.sql.Timestamp.from(now), userId);
    }

    @Override
    public void activateEmailUser(String userId, Instant now) {
        UserEntity user = users.getReferenceById(userId);
        user.emailVerified = true;
        user.status = UserStatus.ACTIVE;
        user.updatedAt = now;
        users.flush();
    }

    @Override
    public boolean consumeEmailVerificationToken(String tokenId, Instant now) {
        return jdbc.update("""
                update email_verification_tokens set consumed_at=?
                where id=? and consumed_at is null and revoked_at is null and expires_at>?
                """, java.sql.Timestamp.from(now), tokenId, java.sql.Timestamp.from(now)) == 1;
    }

    @Override
    public void createSession(AuthenticationSession session, RefreshCredential credential) {
        AuthSessionEntity sessionEntity = toEntity(session);
        sessions.save(sessionEntity);
        refreshTokens.save(toEntity(credential, sessionEntity));
    }

    @Override
    public Optional<RefreshContext> lockRefreshCredential(String tokenHash) {
        return refreshTokens.lockByHash(tokenHash).map(entity -> new RefreshContext(
                toDomain(entity), toDomain(entity.session), toDomain(entity.session.user)));
    }

    @Override
    public boolean replaceRefreshCredential(String oldCredentialId, RefreshCredential replacement, Instant now) {
        if (refreshTokens.consume(oldCredentialId, replacement.id(), now) != 1) {
            return false;
        }
        refreshTokens.save(toEntity(replacement, sessions.getReferenceById(replacement.sessionId())));
        return true;
    }

    @Override
    public void touchSession(String sessionId, Instant now, String deviceName, String approximateIp) {
        sessions.touch(sessionId, now, deviceName, approximateIp);
    }

    @Override
    public void revokeFamily(String tokenFamilyId, Instant now) {
        sessions.revokeFamily(tokenFamilyId, now);
    }

    @Override
    public void revokeAllUserSessions(String userId, Instant now) {
        sessions.revokeAll(userId, now);
    }

    @Override
    public void revokeAllUserSessionsExcept(String userId, String retainedSessionId, Instant now) {
        sessions.revokeAllExcept(userId, retainedSessionId, now);
    }

    @Override
    public boolean isAccessSessionActive(String userId, String sessionId, Instant now, Instant inactivityCutoff) {
        return sessions.isActive(userId, sessionId, now, inactivityCutoff);
    }

    @Override
    public Optional<AuthenticationSession> findSession(String sessionId) {
        return sessions.findById(sessionId).map(this::toDomain);
    }

    @Override
    public List<AuthenticationSession> findActiveUserSessions(String userId, Instant now, Instant inactivityCutoff) {
        return sessions.findActiveByUser(userId, now, inactivityCutoff).stream()
                .map(this::toDomain)
                .toList();
    }

    @Override
    public boolean revokeOwnedSession(String userId, String sessionId, Instant now) {
        return sessions.revokeOwned(userId, sessionId, now) == 1;
    }

    @Override
    public void createOAuthAttempt(OAuthAttempt attempt) {
        OAuthAttemptEntity entity = new OAuthAttemptEntity();
        entity.id = attempt.id();
        entity.provider = attempt.provider();
        entity.stateHash = attempt.stateHash();
        entity.correlationHash = attempt.correlationHash();
        entity.pkceVerifier = attempt.pkceVerifier();
        entity.returnPath = attempt.returnPath();
        entity.createdAt = attempt.createdAt();
        entity.expiresAt = attempt.expiresAt();
        entity.consumedAt = attempt.consumedAt();
        oauthAttempts.save(entity);
    }

    @Override
    public Optional<OAuthAttempt> lockOAuthAttempt(String correlationHash) {
        return oauthAttempts.findByCorrelationHash(correlationHash).map(this::toDomain);
    }

    @Override
    public boolean consumeOAuthAttempt(String attemptId, Instant now) {
        return oauthAttempts.consume(attemptId, now) == 1;
    }

    @Override
    @Transactional
    public boolean convertTrial(String trialTokenHash, String userId, Instant now) {
        users.flush(); // JDBC shares the JPA transaction, but does not flush pending user inserts.
        jdbc.queryForList("select id from users where id=? for update", userId);
        TrialSessionEntity trial = trialSessions.findByTokenHash(trialTokenHash).orElse(null);
        if (trial == null || trial.owner != null || !now.isBefore(trial.expiresAt)) {
            return false;
        }
        billing.convertOwner(new Owner("trial", trial.id),
                new Owner("user", userId));
        trial.owner = users.getReferenceById(userId);
        trial.convertedAt = now;
        // JDBC does not trigger JPA auto-flush; the new user must exist before the ownership FK update.
        trialSessions.flush();
        jdbc.update(
                "update products set owner_user_id = ?, owner_trial_session_id = null where owner_trial_session_id = ?",
                userId,
                trial.id);
        return true;
    }

    @Override
    @Transactional
    public void initializeBilling(String userId) {
        users.flush();
        var rows = jdbc.queryForList("select id from users where id=? and status='ACTIVE' for update", String.class, userId);
        if (rows.isEmpty()) return; // Identity availability is enforced by auth; never grant an unknown owner.
        var user = new Owner("user", userId);
        var trials = jdbc.queryForList("select id from trial_sessions where owner_user_id=? order by id for update", String.class, userId);
        for (String trialId : trials) {
            boolean linked = jdbc.queryForObject("""
                    select exists(select 1 from billing_owners t
                    join billing_wallets tw on tw.account_id=t.account_id
                    join billing_wallet_links tl on tl.wallet_id=tw.id
                    join billing_owners u on u.kind='user' and u.subject=?
                    join billing_wallets uw on uw.account_id=u.account_id
                    join billing_wallet_links ul on ul.wallet_id=uw.id
                    where t.kind='trial' and t.subject=? and tl.canonical_wallet_id=ul.canonical_wallet_id)
                    """, Boolean.class, userId, trialId);
            if (!linked) billing.convertOwner(new Owner("trial", trialId), user);
        }
        billing.grantTrial(user, "user:" + userId);
    }

    private UserAccount toDomain(UserEntity entity) {
        return new UserAccount(
                entity.id,
                entity.email,
                entity.emailVerified,
                entity.displayName,
                entity.avatarUrl == null ? null : URI.create(entity.avatarUrl),
                entity.status,
                entity.createdAt,
                entity.updatedAt);
    }

    private AuthIdentity toDomain(AuthIdentityEntity entity) {
        return new AuthIdentity(
                entity.id,
                entity.user.id,
                entity.provider,
                entity.providerUserId,
                entity.passwordHash,
                entity.createdAt,
                entity.updatedAt);
    }

    private AuthenticationSession toDomain(AuthSessionEntity entity) {
        return new AuthenticationSession(
                entity.id,
                entity.user.id,
                entity.tokenFamilyId,
                entity.createdAt,
                entity.lastActivityAt,
                entity.absoluteExpiresAt,
                entity.revokedAt,
                entity.deviceName,
                entity.approximateIp);
    }

    private RefreshCredential toDomain(RefreshTokenEntity entity) {
        return new RefreshCredential(
                entity.id,
                entity.session.id,
                entity.tokenHash,
                entity.createdAt,
                entity.consumedAt,
                entity.rotatedAt,
                entity.replacementTokenId);
    }

    private OAuthAttempt toDomain(OAuthAttemptEntity entity) {
        return new OAuthAttempt(
                entity.id,
                entity.provider,
                entity.stateHash,
                entity.correlationHash,
                entity.pkceVerifier,
                entity.returnPath,
                entity.createdAt,
                entity.expiresAt,
                entity.consumedAt);
    }

    private UserEntity toEntity(UserAccount user) {
        UserEntity entity = new UserEntity();
        entity.id = user.id();
        entity.email = user.email();
        entity.emailVerified = user.emailVerified();
        entity.displayName = user.displayName();
        entity.avatarUrl = user.avatarUrl() == null ? null : user.avatarUrl().toString();
        entity.status = user.status();
        entity.createdAt = user.createdAt();
        entity.updatedAt = user.updatedAt();
        return entity;
    }

    private AuthIdentityEntity toEntity(AuthIdentity identity, UserEntity user) {
        AuthIdentityEntity entity = new AuthIdentityEntity();
        entity.id = identity.id();
        entity.user = user;
        entity.provider = identity.provider();
        entity.providerUserId = identity.providerUserId();
        entity.passwordHash = identity.passwordHash();
        entity.createdAt = identity.createdAt();
        entity.updatedAt = identity.updatedAt();
        return entity;
    }

    private AuthSessionEntity toEntity(AuthenticationSession session) {
        AuthSessionEntity entity = new AuthSessionEntity();
        entity.id = session.id();
        entity.user = users.getReferenceById(session.userId());
        entity.tokenFamilyId = session.tokenFamilyId();
        entity.createdAt = session.createdAt();
        entity.lastActivityAt = session.lastActivityAt();
        entity.absoluteExpiresAt = session.absoluteExpiresAt();
        entity.revokedAt = session.revokedAt();
        entity.deviceName = session.deviceName();
        entity.approximateIp = session.approximateIp();
        return entity;
    }

    private RefreshTokenEntity toEntity(RefreshCredential credential, AuthSessionEntity session) {
        RefreshTokenEntity entity = new RefreshTokenEntity();
        entity.id = credential.id();
        entity.session = session;
        entity.tokenHash = credential.tokenHash();
        entity.createdAt = credential.createdAt();
        entity.consumedAt = credential.consumedAt();
        entity.rotatedAt = credential.rotatedAt();
        entity.replacementTokenId = credential.replacementTokenId();
        return entity;
    }
}
