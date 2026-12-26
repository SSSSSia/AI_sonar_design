package com.sonarcad.app.edge;

import com.sonarcad.auth.security.JwtService;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletRequestWrapper;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Collections;
import java.util.Enumeration;
import java.util.List;
import java.util.Locale;
import java.util.TreeSet;
import java.util.regex.Pattern;

/** 8080 是唯一对外身份边界。所有信任头均由验签后的身份生成。 */
final class EdgeAccessFilter extends OncePerRequestFilter {
    // 会话实体和 WS 使用紧凑 UUID，部分数据库回调使用带连字符的 UUID。
    private static final String SESSION = "(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})";
    private static final Pattern EVENT = Pattern.compile("/api/v1/workflow/sessions/" + SESSION + "/events");
    private static final Pattern MESSAGE = Pattern.compile("/internal/sessions/" + SESSION + "/messages");

    private final JwtService jwt;
    private final byte[] secret;
    private final EdgeRateLimiter limits;
    private final PythonProxy proxy;

    EdgeAccessFilter(JwtService jwt, String serviceToken, EdgeRateLimiter limits, PythonProxy proxy) {
        this.jwt = jwt;
        this.secret = serviceToken.isBlank() ? new byte[0] : serviceToken.getBytes(StandardCharsets.UTF_8);
        this.limits = limits;
        this.proxy = proxy;
    }

    private record Identity(String id, List<String> roles) {}

    private boolean trusted(String value) {
        return value != null && secret.length > 0
                && MessageDigest.isEqual(secret, value.getBytes(StandardCharsets.UTF_8));
    }

    private Identity user(String token) {
        if (token == null) return null;
        try {
            var parsed = jwt.parse(token);
            String id = parsed.userId();
            if (id == null || id.isBlank() || id.equals("py-engine-worker") || id.equals("system-cleanup")
                    || parsed.roles().contains("internal")) return null;
            return new Identity(id, parsed.roles());
        } catch (io.jsonwebtoken.JwtException | IllegalArgumentException ex) {
            return null;
        }
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
            throws IOException, ServletException {
        String path = request.getRequestURI();
        boolean post = "POST".equals(request.getMethod());
        String auth = request.getHeader("Authorization");
        String bearer = auth != null && auth.startsWith("Bearer ") ? auth.substring(7) : null;
        boolean internal = path.startsWith("/internal/");
        boolean python = PythonProxy.matches(path);
        Identity who = null;
        if (post && path.equals("/internal/alerts") && trusted(bearer)) {
            who = new Identity("alertmanager", List.of("internal"));
        } else if (post && trusted(request.getHeader("X-Internal-Token")) &&
                (MESSAGE.matcher(path).matches() || EVENT.matcher(path).matches())) {
            // 原服务回调跨项目进行阶段确认，仅在此处授予所需角色。
            who = new Identity("py-engine-worker", internal ? List.of("internal") : List.of("admin"));
        } else if (internal) {
            error(response, 401, "无效的内部服务凭证", 0);
            return;
        } else if (path.startsWith("/api/v1/") && !(post && path.equals("/api/v1/auth/login"))) {
            who = user(bearer);
            if (who == null) {
                error(response, 401, bearer == null ? "缺少 Bearer Token" : "Token 无效或已过期", 0);
                return;
            }
        }

        if (!limits.allow(path, who == null ? request.getRemoteAddr() : who.id(), python)) {
            error(response, 429, "操作过于频繁，请稍后重试", limits.retrySeconds);
            return;
        }
        HttpServletRequest clean = new VerifiedRequest(request, who);
        if (who != null) {
            var authorities = who.roles().stream().map(r -> new SimpleGrantedAuthority("ROLE_" + r)).toList();
            var context = SecurityContextHolder.createEmptyContext();
            context.setAuthentication(new UsernamePasswordAuthenticationToken(who.id(), null, authorities));
            SecurityContextHolder.setContext(context);
            // Python 路由必须先验 JWT。这里在 MVC 的 MultipartResolver 之前转发，原样保留上传边界。
            if (python) {
                proxy.forward(clean, response);
                return;
            }
        }
        chain.doFilter(clean, response);
    }

    static void error(HttpServletResponse response, int code, String message, int retry) throws IOException {
        response.setStatus(code);
        response.setContentType("application/json;charset=UTF-8");
        if (retry > 0) response.setHeader("Retry-After", Integer.toString(retry));
        String suffix = retry > 0 ? ",\"retryAfterSeconds\":" + retry : "";
        response.getOutputStream().write(("{\"code\":" + code + ",\"message\":\"" + message
                + "\",\"data\":null,\"trace_id\":\"gateway\"" + suffix + "}").getBytes(StandardCharsets.UTF_8));
    }

    private static final class VerifiedRequest extends HttpServletRequestWrapper {
        private final Identity who;

        VerifiedRequest(HttpServletRequest request, Identity who) {
            super(request);
            this.who = who;
        }

        private static boolean reserved(String name) {
            String key = name.toLowerCase(Locale.ROOT);
            return key.startsWith("x-user-") || key.equals("x-internal-token") ||
                    key.equals("x-forwarded-for") || key.equals("forwarded");
        }

        @Override public String getHeader(String name) {
            if (!reserved(name)) return super.getHeader(name);
            if (who == null) return null;
            if ("X-User-Id".equalsIgnoreCase(name)) return who.id();
            if ("X-User-Roles".equalsIgnoreCase(name)) return String.join(",", who.roles());
            return null;
        }

        @Override public Enumeration<String> getHeaders(String name) {
            if (!reserved(name)) return super.getHeaders(name);
            String header = getHeader(name);
            return header == null ? Collections.emptyEnumeration() : Collections.enumeration(List.of(header));
        }

        @Override public Enumeration<String> getHeaderNames() {
            var headers = new TreeSet<>(String.CASE_INSENSITIVE_ORDER);
            super.getHeaderNames().asIterator().forEachRemaining(n -> {
                if (!reserved(n)) headers.add(n);
            });
            if (who != null) {
                headers.add("X-User-Id");
                headers.add("X-User-Roles");
            }
            return Collections.enumeration(headers);
        }
    }
}
