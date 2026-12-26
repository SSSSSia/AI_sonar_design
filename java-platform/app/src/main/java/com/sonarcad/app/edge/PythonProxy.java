package com.sonarcad.app.edge;

import io.github.resilience4j.circuitbreaker.CallNotPermittedException;
import io.github.resilience4j.circuitbreaker.CircuitBreaker;
import io.github.resilience4j.circuitbreaker.CircuitBreakerConfig;
import jakarta.annotation.PreDestroy;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

/** 只允许指定 API 到预配置的 py-engine；不转发凭证、Cookie 或客户端自报的身份。 */
@Component
final class PythonProxy {
    private static final Set<String> ROUTES = Set.of("kb", "cad", "cad-agent", "logs", "metadata", "llm", "attachments");
    private static final List<String> REQUEST = List.of("Accept", "Content-Type", "Content-Encoding",
            "Range", "If-Range", "If-None-Match", "If-Modified-Since", "X-User-Id", "X-User-Roles");
    private static final List<String> RESPONSE = List.of("Content-Type", "Content-Length", "Content-Encoding",
            "Content-Disposition", "Content-Range", "Accept-Ranges", "Cache-Control", "ETag", "Last-Modified",
            "Retry-After", "Allow", "Vary", "X-IR-Version", "X-Convert-State");
    private static final Duration TIMEOUT = Duration.ofSeconds(120);

    private final String base;
    private final HttpClient client;
    private final int retrySeconds;
    private final CircuitBreaker breaker = CircuitBreaker.of("pyEngine", CircuitBreakerConfig.custom()
            .slidingWindowSize(20).minimumNumberOfCalls(10).failureRateThreshold(60)
            .waitDurationInOpenState(Duration.ofSeconds(30)).permittedNumberOfCallsInHalfOpenState(3).build());
    private final ScheduledThreadPoolExecutor deadline = new ScheduledThreadPoolExecutor(1, task -> {
        Thread thread = new Thread(task, "py-response-timeout");
        thread.setDaemon(true);
        return thread;
    });

    @Autowired
    PythonProxy(@Value("${py-engine.base-url:http://127.0.0.1:8090}") String base,
                @Value("${CB_RETRY_AFTER_SECONDS:30}") int retrySeconds) {
        this(base, retrySeconds, HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1)
                .followRedirects(HttpClient.Redirect.NEVER).connectTimeout(Duration.ofSeconds(3)).build());
    }

    PythonProxy(String base, int retrySeconds, HttpClient client) {
        this.base = base.replaceFirst("/+$", "");
        this.client = client;
        this.retrySeconds = retrySeconds;
        deadline.setRemoveOnCancelPolicy(true);
    }

    @PreDestroy void close() {
        deadline.shutdownNow();
    }

    static boolean matches(String path) {
        if (path.equals("/api/v1/healthz")) return true;
        String prefix = "/api/v1/";
        if (!path.startsWith(prefix)) return false;
        int end = path.indexOf('/', prefix.length());
        return ROUTES.contains(path.substring(prefix.length(), end == -1 ? path.length() : end));
    }

    HttpRequest outbound(HttpServletRequest req) throws IOException {
        String query = req.getQueryString();
        URI uri = URI.create(base + req.getRequestURI() + (query == null ? "" : "?" + query));
        var builder = HttpRequest.newBuilder(uri).timeout(TIMEOUT);
        for (String name : REQUEST) {
            String value = req.getHeader(name);
            if (value != null) builder.header(name, value);
        }
        builder.header("X-Forwarded-For", req.getRemoteAddr());
        long length = req.getContentLengthLong();
        var body = HttpRequest.BodyPublishers.noBody();
        if (length > 0 || (length < 0 && (req.getHeader("Transfer-Encoding") != null
                || !Set.of("GET", "HEAD", "OPTIONS").contains(req.getMethod())))) {
            // Servlet 输入流不可重放。保留 multipart 边界和原始字节，不缓存大文件。
            var input = new AtomicReference<InputStream>(req.getInputStream());
            body = HttpRequest.BodyPublishers.ofInputStream(() -> input.getAndSet(null));
            if (length > 0) body = HttpRequest.BodyPublishers.fromPublisher(body, length);
        }
        return builder.method(req.getMethod(), body).build();
    }

    void forward(HttpServletRequest req, HttpServletResponse res) throws IOException {
        HttpRequest request;
        try {
            request = outbound(req);
        } catch (IllegalArgumentException ex) {
            EdgeAccessFilter.error(res, 400, "请求地址或请求头不合法", 0);
            return;
        }
        HttpResponse<InputStream> reply;
        try {
            var send = (java.util.concurrent.Callable<HttpResponse<InputStream>>) () ->
                    client.send(request, HttpResponse.BodyHandlers.ofInputStream());
            reply = req.getRequestURI().equals("/api/v1/healthz") ? send.call() : breaker.executeCallable(send);
        } catch (Exception ex) {
            if (ex instanceof InterruptedException) Thread.currentThread().interrupt();
            String reason = ex instanceof CallNotPermittedException ? "算力服务暂时熔断" : "无法连接算力服务或响应超时";
            EdgeAccessFilter.error(res, 503, reason + "，请稍后核对操作结果，避免重复提交", retrySeconds);
            return;
        }

        try (var stream = reply.body()) {
            res.setStatus(reply.statusCode());
            for (String name : RESPONSE) {
                reply.headers().firstValue(name).ifPresent(value -> res.setHeader(name, value));
            }
            // FastAPI 路径规范化的 307 必须留在同一入口，不能把浏览器导向内部端口。
            reply.headers().firstValue("Location").filter(url -> url.startsWith(base + "/api/v1/"))
                    .ifPresent(url -> res.setHeader("Location", url.substring(base.length())));
            // ofInputStream 在收到响应头时即完成，单独限制下游响应体的读取时间。
            var timeout = deadline.schedule(() -> {
                try { stream.close(); } catch (IOException ignored) { }
            }, TIMEOUT.toSeconds(), TimeUnit.SECONDS);
            try {
                stream.transferTo(res.getOutputStream());
            } finally {
                timeout.cancel(false);
            }
        }
    }
}
