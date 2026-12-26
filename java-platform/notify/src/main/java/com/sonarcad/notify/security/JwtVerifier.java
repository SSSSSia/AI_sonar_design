package com.sonarcad.notify.security;

import io.jsonwebtoken.JwtException;
import io.jsonwebtoken.JwtParser;
import io.jsonwebtoken.Jwts;
import io.jsonwebtoken.security.Keys;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;

/** 与登录服务使用同一 JWT 库及密钥规则，保留过期时间用于存量 WS 连接复核。 */
@Component
public class JwtVerifier {
    private final JwtParser parser;

    public JwtVerifier(@Value("${jwt.secret}") String secret) {
        var key = Keys.hmacShaKeyFor(secret.getBytes(StandardCharsets.UTF_8));
        this.parser = Jwts.parser().verifyWith(key).build();
    }

    public record Principal(String subject, long expiresAt) {}

    public String verify(String token) {
        return verified(token).subject();
    }

    public Principal verified(String token) {
        if (token == null || token.isBlank()) throw new IllegalArgumentException("缺少 token");
        try {
            var claims = parser.parseSignedClaims(token).getPayload();
            if (claims.getSubject() == null || claims.getSubject().isBlank() || claims.getExpiration() == null) {
                throw new IllegalArgumentException("token 缺少用户标识或过期时间");
            }
            return new Principal(claims.getSubject(), claims.getExpiration().toInstant().getEpochSecond());
        } catch (JwtException error) {
            throw new IllegalArgumentException("Token 无效或已过期", error);
        }
    }
}
