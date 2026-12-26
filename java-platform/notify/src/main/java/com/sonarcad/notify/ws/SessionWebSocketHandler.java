package com.sonarcad.notify.ws;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.sonarcad.notify.security.JwtVerifier;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.socket.CloseStatus;
import org.springframework.web.socket.TextMessage;
import org.springframework.web.socket.WebSocketSession;
import org.springframework.web.socket.handler.TextWebSocketHandler;

import java.io.IOException;
import java.net.URI;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArraySet;

/**
 * 会话频道 WS hub：/ws/api/v1/ws/sessions/{sid}?token=JWT（消息信封见 contracts/ws/）。
 * 内存订阅表即可——推送是增强而非权威（进度可由 HTTP 对账收敛），不做持久化订阅。
 */
@Component
public class SessionWebSocketHandler extends TextWebSocketHandler {

    private static final Logger log = LoggerFactory.getLogger(SessionWebSocketHandler.class);
    private static final String PATH_PREFIX = "/ws/api/v1/ws/sessions/";

    private final ConcurrentHashMap<String, Set<WebSocketSession>> subscribers = new ConcurrentHashMap<>();
    private final ObjectMapper mapper = new ObjectMapper();

    private final org.springframework.jdbc.core.JdbcTemplate db;
    public SessionWebSocketHandler(org.springframework.jdbc.core.JdbcTemplate db) { this.db = db; }

    boolean visible(JwtVerifier.Principal user, String sid) {
        if (user == null || user.subject().isBlank() || user.expiresAt() <= java.time.Instant.now().getEpochSecond())
            return false;
        try {
            return Boolean.TRUE.equals(db.queryForObject(
                "SELECT can_read_design(?::uuid,?::text)",Boolean.class,user.subject(),sid));
        } catch (RuntimeException ex) {
            log.warn("暂时无法核实订阅权限，暂停推送");
            return false;
        }
    }

    private boolean active(WebSocketSession ws) {
        if (!ws.isOpen()) return false;
        Object who = ws.getAttributes().get("principal");
        if (who instanceof JwtVerifier.Principal p && visible(p,sidOf(ws))) return true;
        try { ws.close(CloseStatus.POLICY_VIOLATION); } catch (IOException ignored) {}
        return false;
    }

    @Override
    public void afterConnectionEstablished(WebSocketSession session) {
        if (!active(session)) return;
        String sid = channel(sidOf(session));
        subscribers.compute(sid, (k, old) -> {
            Set<WebSocketSession> set = old == null ? new CopyOnWriteArraySet<>() : old;
            set.add(session);
            return set;
        });
        log.debug("WS 订阅 sid={}（当前 {} 个订阅者）", sid, subscriberCount(sid));
    }

    @Override
    public void afterConnectionClosed(WebSocketSession session, CloseStatus status) {
        subscribers.computeIfPresent(channel(sidOf(session)), (key, set) -> {
            set.remove(session);
            return set.isEmpty() ? null : set;
        });
    }

    /** 向会话频道广播；返回实际送达的订阅者数。单 session 加锁发送，避免并发写帧。 */
    public int broadcast(String sid, Object envelope) {
        String json;
        try {
            json = mapper.writeValueAsString(envelope);
        } catch (IOException e) {
            throw new IllegalStateException("WS 消息序列化失败", e);
        }
        Set<WebSocketSession> set = subscribers.get(channel(sid));
        if (set == null || set.isEmpty()) {
            return 0;
        }
        int delivered = 0;
        for (WebSocketSession ws : set) {
            if (!active(ws)) {
                set.remove(ws);
                continue;
            }
            try {
                synchronized (ws) {
                    ws.sendMessage(new TextMessage(json));
                }
                delivered++;
            } catch (IOException e) {
                set.remove(ws);
                log.debug("WS 发送失败，移除订阅者：{}", e.getMessage());
            }
        }
        return delivered;
    }

    /** 向全部存活会话频道广播（T10.1c 告警通道：监控告警无会话归属，到达所有在连客户端）。返回送达数。 */
    public int broadcastAll(Object envelope) {
        String json;
        try {
            json = mapper.writeValueAsString(envelope);
        } catch (IOException e) {
            throw new IllegalStateException("WS 消息序列化失败", e);
        }
        int delivered = 0;
        for (Set<WebSocketSession> set : subscribers.values()) {
            for (WebSocketSession ws : set) {
                if (!active(ws)) {
                    set.remove(ws);
                    continue;
                }
                try {
                    synchronized (ws) {
                        ws.sendMessage(new TextMessage(json));
                    }
                    delivered++;
                } catch (IOException e) {
                    set.remove(ws);
                    log.debug("WS 全播发送失败，移除订阅者：{}", e.getMessage());
                }
            }
        }
        return delivered;
    }

    public int subscriberCount(String sid) {
        Set<WebSocketSession> set = subscribers.get(channel(sid));
        return set == null ? 0 : set.size();
    }

    // UI uses compact IDs, while JDBC's outbox returns hyphenated UUIDs.
    // Normalize only the subscription key, never the payload or access-control input.
    private static String channel(String sid) {
        return sid.replace("-", "").toLowerCase(Locale.ROOT);
    }

    private String sidOf(WebSocketSession session) {
        URI uri = session.getUri();
        String path = uri == null ? "" : uri.getPath();
        if (!path.startsWith(PATH_PREFIX) || path.length() <= PATH_PREFIX.length()) {
            throw new IllegalArgumentException("非法 WS 路径: " + path);
        }
        return path.substring(PATH_PREFIX.length());
    }
}
