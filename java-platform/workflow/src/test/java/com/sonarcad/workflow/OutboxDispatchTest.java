package com.sonarcad.workflow;

import com.sonarcad.workflow.mq.*;
import com.sonarcad.workflow.web.SessionAccess;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.rabbit.connection.CorrelationData;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;

import java.util.List;
import static org.mockito.Mockito.*;
import static org.junit.jupiter.api.Assertions.*;

class OutboxDispatchTest {
    @Test void publishWaitsForCommitAndRetryKeepsId() {
        var db = mock(TaskOutbox.class);
        var broker = mock(RabbitTemplate.class);
        var publisher = new TaskPublisher(broker,db);
        publisher.publishA4Task("session");
        verify(db).enqueue("session","A4",null);
        verifyNoInteractions(broker);
        var job = new TaskOutbox.Job("stable","session","A4","model","scheme",null,1);
        var retry = new TaskOutbox.Job("stable","session","A4","model","scheme",null,2);
        when(db.claim()).thenReturn(List.of(job)).thenReturn(List.of(retry)).thenReturn(List.of());
        doAnswer(inv -> {
            CorrelationData receipt = inv.getArgument(3);
            receipt.getFuture().complete(new CorrelationData.Confirm(false,"offline"));
            return null;
        }).doAnswer(inv -> {
            CorrelationData receipt = inv.getArgument(3);
            receipt.getFuture().complete(new CorrelationData.Confirm(true,null));
            return null;
        }).when(broker).send(eq(TaskPublisher.EXCHANGE),eq("task.a4"),any(Message.class),any(CorrelationData.class));
        var dispatcher = new OutboxDispatcher(db,publisher);
        dispatcher.drain();
        verify(db).defer(eq(job),anyString());
        verify(db,never()).finish(any());
        dispatcher.drain();
        verify(db).finish(retry);
        var messages = ArgumentCaptor.forClass(Message.class);
        verify(broker,times(2)).send(anyString(),eq("task.a4"),messages.capture(),any(CorrelationData.class));
        for (Message message : messages.getAllValues()) {
            assertEquals("stable",message.getMessageProperties().getHeaders().get("id"));
            String body = new String(message.getBody(),java.nio.charset.StandardCharsets.UTF_8);
            assertTrue(body.contains("\"input_id\":\"model\"") && body.contains("\"ir2_id\":\"scheme\""));
        }
    }

    @Test void memberCanLoseProjectAccess() {
        var jdbc = mock(JdbcTemplate.class);
        var access = new SessionAccess(jdbc);
        String uid = "00000000-0000-0000-0000-000000000001";
        var user = UsernamePasswordAuthenticationToken.authenticated(uid, null, List.of());
        when(jdbc.queryForObject(anyString(),eq(Boolean.class),eq(uid),eq("mine"))).thenReturn(true,false);
        assertTrue(access.canRead(user,"mine"));
        assertFalse(access.canRead(user,"other"));
        assertFalse(access.canRead(user,"mine"));
        assertFalse(access.canReadTrace(user,"other"));
    }
}
