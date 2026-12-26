package com.sonarcad.app.edge;

import com.sonarcad.auth.security.JwtService;
import com.sonarcad.workflow.session.SessionService;
import com.sonarcad.workflow.web.SessionController;
import jakarta.servlet.FilterChain;
import jakarta.servlet.http.HttpServletRequest;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.aop.framework.ProxyFactory;
import org.springframework.security.access.AccessDeniedException;
import org.springframework.security.authorization.method.AuthorizationManagerBeforeMethodInterceptor;
import org.springframework.mock.env.MockEnvironment;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.security.core.context.SecurityContextHolder;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.http.HttpClient;
import java.net.http.HttpHeaders;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Flow;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

/** 内存 Servlet 请求与模拟 py-engine，无监听端口或外部依赖。 */
class EdgeAccessFilterTest {
    private static final String SID = "11111111-2222-3333-4444-555555555555";
    private static final String TOKEN = "test-worker-only";
    private static final String EVENTS = "/api/v1/workflow/sessions/" + SID + "/events";
    private static final String MESSAGES = "/internal/sessions/" + SID + "/messages";
    private final JwtService jwt = new JwtService("test-only-" + "0".repeat(48), 1);
    private final HttpClient client = mock(HttpClient.class);
    private final PythonProxy proxy = new PythonProxy("http://engine:8090/", 30, client);
    private final EdgeRateLimiter limiter = new EdgeRateLimiter(new MockEnvironment());
    private final EdgeAccessFilter filter = new EdgeAccessFilter(jwt, TOKEN, limiter, proxy);
    private final MockHttpServletResponse response = new MockHttpServletResponse();
    private final FilterChain chain = mock(FilterChain.class);

    @AfterEach void clean() {
        SecurityContextHolder.clearContext();
        proxy.close();
    }

    private MockHttpServletRequest signed(String method, String path) {
        var req = new MockHttpServletRequest(method, path);
        req.addHeader("Authorization", "Bearer " + jwt.generate("actual", "reader", List.of("viewer")));
        req.addHeader("X-User-Id", "py-engine-worker");
        req.addHeader("X-User-Roles", "admin");
        req.addHeader("X-Forwarded-For", "untrusted");
        return req;
    }

    @Test void jwtReplacesAllIdentityHeadersAndSuppliesRbac() throws Exception {
        filter.doFilter(signed("GET", "/api/v1/projects"), response, (request, res) -> {
            var verified = (HttpServletRequest) request;
            assertThat(verified.getHeader("x-user-id")).isEqualTo("actual");
            assertThat(Collections.list(verified.getHeaders("x-User-Roles"))).containsExactly("viewer");
            assertThat(verified.getHeader("X-Forwarded-For")).isNull();
            assertThat(verified.getHeader("Authorization")).startsWith("Bearer ");
            var principal = SecurityContextHolder.getContext().getAuthentication();
            assertThat(principal.getName()).isEqualTo("actual");
            assertThat(principal.getAuthorities()).extracting("authority").containsExactly("ROLE_viewer");
        });
        assertThat(response.getStatus()).isEqualTo(200);
    }

    @Test void workerMustPossessSecretAndOnlyUsesTwoPostRoutes() throws Exception {
        for (String path : List.of(EVENTS, MESSAGES, EVENTS.replace("-", ""), MESSAGES.replace("-", ""))) {
            var req = new MockHttpServletRequest("POST", path);
            req.addHeader("X-Internal-Token", TOKEN);
            filter.doFilter(req, response, (request, res) -> {
                var verified = (HttpServletRequest) request;
                assertThat(verified.getHeader("X-User-Id")).isEqualTo("py-engine-worker");
                assertThat(verified.getHeader("X-Internal-Token")).isNull();
                assertThat(verified.getHeader("X-User-Roles")).isEqualTo(path.endsWith("/events") ? "admin" : "internal");
            });
            assertThat(response.getStatus()).isEqualTo(200);
        }
        var wrong = new MockHttpServletRequest("GET", "/api/v1/auth/users");
        wrong.addHeader("X-Internal-Token", TOKEN);
        filter.doFilter(wrong, response, chain);
        assertThat(response.getStatus()).isEqualTo(401);
        verifyNoInteractions(chain, client);
    }

    @Test void stageEventsRequireWorkerAndWorkerCannotStartSession() throws Exception {
        var service = mock(SessionService.class);
        var proxyFactory = new ProxyFactory(new SessionController(service, null, null, null, null));
        proxyFactory.addAdvisor(AuthorizationManagerBeforeMethodInterceptor.preAuthorize());
        var controller = (SessionController) proxyFactory.getProxy();
        var done = new SessionController.FireEventRequest("STAGE_DONE", "A3", 4);
        var start = new SessionController.FireEventRequest("START", null, null);
        var worker = new MockHttpServletRequest("POST", EVENTS);
        worker.addHeader("X-Internal-Token", TOKEN);
        filter.doFilter(worker, response, (request, res) -> {
            assertThatThrownBy(() -> controller.fireEvent(SID, start, "py-engine-worker", "admin"))
                    .isInstanceOf(AccessDeniedException.class);
            controller.fireEvent(SID, done, "py-engine-worker", "admin");
        });
        verify(service).finishStage(SID, "A3", 4, false);
        var admin = new MockHttpServletRequest("POST", EVENTS);
        admin.addHeader("Authorization", "Bearer " + jwt.generate("admin-id", "admin", List.of("admin")));
        filter.doFilter(admin, response, (request, res) -> {
            assertThatThrownBy(() -> controller.fireEvent(SID, done, "admin-id", "admin"))
                    .isInstanceOf(AccessDeniedException.class);
            controller.fireEvent(SID, start, "admin-id", "admin");
        });
        verify(service).fireEvent(SID, com.sonarcad.workflow.statemachine.PipelineEvent.START);
    }

    @Test void noImplicitTrustEvenWhenSecretNotConfigured() throws Exception {
        var denied = new EdgeAccessFilter(jwt, "", limiter, proxy);
        for (var req : List.of(signed("POST", MESSAGES), new MockHttpServletRequest("POST", EVENTS),
                new MockHttpServletRequest("GET", "/api/v1/healthz"), signed("POST", "/internal/alerts"))) {
            req.addHeader("X-Internal-Token", "");
            denied.doFilter(req, response, chain);
            assertThat(response.getStatus()).isEqualTo(401);
        }
        verifyNoInteractions(chain, client);
    }

    @Test void loginAndWsReachTheirNativeHandlersWithoutClientTrustHeaders() throws Exception {
        for (var req : List.of(new MockHttpServletRequest("POST", "/api/v1/auth/login"),
                new MockHttpServletRequest("GET", "/ws/api/v1/ws/sessions/" + SID))) {
            req.addHeader("X-User-Id", "injected");
            filter.doFilter(req, response, (request, res) -> {
                assertThat(((HttpServletRequest)request).getHeader("X-User-Id")).isNull();
                ((jakarta.servlet.http.HttpServletResponse)res).setStatus(204);
            });
            assertThat(response.getStatus()).isEqualTo(204);
        }
    }

    @Test void onlyKnownPythonPrefixesAreProxied() {
        for (String prefix : List.of("kb", "cad", "cad-agent", "logs", "metadata", "llm", "attachments"))
            assertThat(PythonProxy.matches("/api/v1/" + prefix + "/items")).isTrue();
        assertThat(PythonProxy.matches("/api/v1/healthz")).isTrue();
        for (String path : List.of("/api/v1/cad-other", "/api/v1/workflow/sessions", "/internal/alerts",
                "/api/v1/healthz/internal", "/api/v1/notifications", "/api/v1/projects"))
            assertThat(PythonProxy.matches(path)).isFalse();
    }

    @Test void multipartAndBinaryDownloadRetainBytesAndNoCredentials() throws Exception {
        var req = signed("POST", "/api/v1/kb/documents");
        req.addHeader("X-Internal-Token", TOKEN);
        req.addHeader("Cookie", "session=pseudo");
        req.setQueryString("tag=foo%2Fbar&limit=2");
        req.setContentType("multipart/form-data; boundary=abc");
        byte[] bytes = "--abc\r\n\r\n资料\u0000\r\n--abc--\r\n".getBytes(StandardCharsets.UTF_8);
        req.setContent(bytes);
        @SuppressWarnings("unchecked") HttpResponse<InputStream> reply = mock(HttpResponse.class);
        when(reply.statusCode()).thenReturn(206);
        when(reply.headers()).thenReturn(HttpHeaders.of(Map.of("Content-Disposition", List.of("attachment"),
                "Content-Type", List.of("model/gltf-binary"), "Content-Range", List.of("bytes 1-2/3"),
                "X-IR-Version", List.of("3"), "X-Convert-State", List.of("ready"),
                "Set-Cookie", List.of("secret")), (k,v) -> true));
        when(reply.body()).thenReturn(new ByteArrayInputStream(new byte[]{1, 2}));
        var captured = ArgumentCaptor.forClass(HttpRequest.class);
        when(client.send(captured.capture(), any(HttpResponse.BodyHandler.class))).thenReturn(reply);
        filter.doFilter(req, response, chain);
        verifyNoInteractions(chain);
        var sent = captured.getValue();
        assertThat(sent.uri().toString()).isEqualTo("http://engine:8090/api/v1/kb/documents?tag=foo%2Fbar&limit=2");
        assertThat(sent.headers().firstValue("X-User-Id")).contains("actual");
        assertThat(sent.headers().firstValue("X-User-Roles")).contains("viewer");
        assertThat(sent.headers().firstValue("Content-Type")).contains("multipart/form-data; boundary=abc");
        for (String header : List.of("Authorization", "X-Internal-Token", "Cookie"))
            assertThat(sent.headers().firstValue(header)).isEmpty();
        var body = sent.bodyPublisher().orElseThrow();
        assertThat(body.contentLength()).isEqualTo(bytes.length);
        var received = new ByteArrayOutputStream();
        body.subscribe(new Flow.Subscriber<>() {
            public void onSubscribe(Flow.Subscription s) { s.request(Long.MAX_VALUE); }
            public void onNext(ByteBuffer b) { var copy = new byte[b.remaining()]; b.get(copy); received.writeBytes(copy); }
            public void onError(Throwable error) { throw new AssertionError(error); }
            public void onComplete() {}
        });
        assertThat(received.toByteArray()).containsExactly(bytes);
        assertThat(response.getContentAsByteArray()).containsExactly(1, 2);
        assertThat(response.getStatus()).isEqualTo(206);
        assertThat(response.getHeader("Content-Disposition")).isEqualTo("attachment");
        assertThat(response.getHeader("Content-Range")).isEqualTo("bytes 1-2/3");
        assertThat(response.getHeader("X-IR-Version")).isEqualTo("3");
        assertThat(response.getHeader("X-Convert-State")).isEqualTo("ready");
        assertThat(response.getHeader("Set-Cookie")).isNull();
    }

    @Test void loginThrottlesByRemoteAddress() throws Exception {
        var env = new MockEnvironment().withProperty("RL_AUTH_BURST", "1").withProperty("RL_AUTH_REPLENISH", "0");
        var limited = new EdgeAccessFilter(jwt, TOKEN, new EdgeRateLimiter(env), proxy);
        for (int i = 0; i < 2; i++) {
            var req = new MockHttpServletRequest("POST", "/api/v1/auth/login");
            req.addHeader("X-Forwarded-For", "different-" + i);
            limited.doFilter(req, response, chain);
        }
        verify(chain, times(1)).doFilter(any(), any());
        assertThat(response.getStatus()).isEqualTo(429);
        assertThat(response.getHeader("Retry-After")).isEqualTo("1");
    }

    @Test void unavailableEngineReturnsStructured503WithoutRetry() throws Exception {
        when(client.send(any(), any())).thenThrow(new IOException("transport unavailable"));
        filter.doFilter(signed("GET", "/api/v1/cad/files"), response, chain);
        verify(client, times(1)).send(any(), any());
        assertThat(response.getStatus()).isEqualTo(503);
        assertThat(response.getContentAsString()).contains("retryAfterSeconds").doesNotContain("transport unavailable");
    }
}
