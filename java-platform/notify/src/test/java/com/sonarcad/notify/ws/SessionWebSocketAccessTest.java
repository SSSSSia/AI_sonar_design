package com.sonarcad.notify.ws;

import com.sonarcad.notify.security.JwtVerifier;
import java.net.URI;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.socket.CloseStatus;
import org.springframework.web.socket.WebSocketSession;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class SessionWebSocketAccessTest {
    @Test void compactSubscriptionReceivesOutboxUUID() throws Exception {
        var db = mock(JdbcTemplate.class);
        var hub = new SessionWebSocketHandler(db);
        var ws = mock(WebSocketSession.class);
        String uuid = "a0081629-d4ab-49d6-882a-a649c0bb39dc";
        String compact = uuid.replace("-", "");
        when(ws.isOpen()).thenReturn(true);
        when(ws.getUri()).thenReturn(URI.create("ws://localhost/ws/api/v1/ws/sessions/" + compact));
        when(ws.getAttributes()).thenReturn(Map.of("principal",new JwtVerifier.Principal("u",Long.MAX_VALUE)));
        when(db.queryForObject("SELECT can_read_design(?::uuid,?::text)",Boolean.class,"u",compact))
            .thenReturn(true);
        hub.afterConnectionEstablished(ws);
        assertEquals(1,hub.broadcast(uuid,Map.of("status","running")));
        verify(ws).sendMessage(any());
        hub.afterConnectionClosed(ws,CloseStatus.NORMAL);
        assertEquals(0,hub.subscriberCount(uuid));
    }

    @Test void revokedMemberStopsReceivingAnExistingSubscription() throws Exception {
        var db = mock(JdbcTemplate.class);
        var hub = new SessionWebSocketHandler(db);
        var ws = mock(WebSocketSession.class);
        when(ws.isOpen()).thenReturn(true);
        when(ws.getUri()).thenReturn(URI.create("ws://localhost/ws/api/v1/ws/sessions/s"));
        when(ws.getAttributes()).thenReturn(Map.of("principal",new JwtVerifier.Principal("u",Long.MAX_VALUE)));
        when(db.queryForObject("SELECT can_read_design(?::uuid,?::text)",Boolean.class,"u","s"))
            .thenReturn(true,true,false);
        hub.afterConnectionEstablished(ws);
        assertEquals(1,hub.broadcast("s",Map.of("status","running")));
        assertEquals(0,hub.broadcast("s",Map.of("status","paused")));
        verify(ws).close(CloseStatus.POLICY_VIOLATION);
        verify(ws,times(1)).sendMessage(any());
        assertEquals(0,hub.subscriberCount("s"));
    }

    @Test void expiredAndUnverifiablePrincipalsFailClosed() {
        var db = mock(JdbcTemplate.class);
        var hub = new SessionWebSocketHandler(db);
        assertFalse(hub.visible(null,"s"));
        assertFalse(hub.visible(new JwtVerifier.Principal("u",1),"s"));
        verifyNoInteractions(db);
        when(db.queryForObject("SELECT can_read_design(?::uuid,?::text)",Boolean.class,"u","s"))
            .thenThrow(new IllegalStateException());
        assertFalse(hub.visible(new JwtVerifier.Principal("u",Long.MAX_VALUE),"s"));
    }
}
