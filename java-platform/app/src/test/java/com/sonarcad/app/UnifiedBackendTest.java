package com.sonarcad.app;

import com.sonarcad.notify.store.NotificationService;
import com.sonarcad.workflow.mq.OutboxDispatcher;
import com.sonarcad.workflow.notify.NotifyClient;
import com.sonarcad.workflow.notify.NotifyMessages;
import java.util.Map;
import javax.sql.DataSource;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.context.ApplicationContext;
import org.springframework.security.web.SecurityFilterChain;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.argThat;
import static org.mockito.Mockito.timeout;
import static org.mockito.Mockito.verify;

/** Mock servlet, no listening port, no migrations, no SQL execution or message delivery. */
@SpringBootTest(properties = {
        "jwt.secret=offline-test-only-89637dc74452646ba83b11c69760af8622a3b3e28d69c54b",
        "spring.flyway.enabled=false", "spring.sql.init.mode=never",
        "spring.rabbitmq.dynamic=false", "management.health.defaults.enabled=false"
})
class UnifiedBackendTest {
    @MockBean DataSource db;
    @MockBean OutboxDispatcher outbox;
    @MockBean NotificationService notifications;
    @Autowired ApplicationContext context;
    @Autowired NotifyClient publisher;

    @Test void webSocketAcceptsLoginTokensForAllSupportedSigningKeyLengths() {
        for (int length : new int[] {32, 48, 64}) {
            String key = "x".repeat(length);
            var issuer = new com.sonarcad.auth.security.JwtService(key, 1);
            var verifier = new com.sonarcad.notify.security.JwtVerifier(key);
            var token = issuer.generate("test-user", "reader", java.util.List.of("viewer"));
            assertThat(verifier.verify(token)).isEqualTo("test-user");
            org.assertj.core.api.Assertions.assertThatThrownBy(() ->
                    new com.sonarcad.notify.security.JwtVerifier("y".repeat(length)).verified(token))
                    .isInstanceOf(IllegalArgumentException.class);
        }
    }

    @Test void oneSecurityBoundaryAndAllBusinessControllers() {
        assertThat(context.getBeansOfType(SecurityFilterChain.class)).hasSize(1);
        assertThat(context.getBeansOfType(com.sonarcad.auth.web.AuthController.class)).hasSize(1);
        assertThat(context.getBeansOfType(com.sonarcad.biz.web.ProjectController.class)).hasSize(1);
        assertThat(context.getBeansOfType(com.sonarcad.workflow.web.ReviewController.class)).hasSize(1);
        assertThat(context.getBeansOfType(com.sonarcad.notify.web.NotificationController.class)).hasSize(1);
        assertThat(context.getBeansOfType(com.sonarcad.workflow.audit.AuditMapper.class)).hasSize(1);
        assertThat(context.getBeansOfType(com.sonarcad.auth.audit.AuditMapper.class)).hasSize(1);
        assertThat(context.getBeansOfType(com.sonarcad.biz.audit.AuditMapper.class)).hasSize(1);
        assertThat(context.getResource("classpath:db/migration/V27__project_visibility_and_cleanup.sql").exists()).isTrue();
    }

    @Test void workflowUsesLocalNotificationTransport() {
        Map<String,Object> msg = NotifyMessages.reviewRequest("gate1", "IR2", "2", "review");
        publisher.publish("test-sid", msg);
        verify(notifications, timeout(3000)).persistEnvelope(argThat(item ->
                "test-sid".equals(item.get("session_id")) && "review_request".equals(item.get("type"))));
        assertThat(msg).doesNotContainKey("session_id");
    }
}
