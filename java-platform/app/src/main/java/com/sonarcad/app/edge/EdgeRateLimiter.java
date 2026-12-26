package com.sonarcad.app.edge;

import org.springframework.core.env.Environment;

import java.util.LinkedHashMap;
import java.util.Map;

/** 单进程令牌桶。沿用各组的 RL_* 配置，跨副本部署时应另在统一入口限流。 */
final class EdgeRateLimiter {
    private final Group auth, workflow, py, notify;
    final int retrySeconds;

    EdgeRateLimiter(Environment env) {
        auth = new Group(env, "AUTH", 10, 30);
        workflow = new Group(env, "WF", 50, 150);
        py = new Group(env, "PY", 20, 60);
        notify = new Group(env, "NOTIFY", 20, 60);
        retrySeconds = env.getProperty("RL_RETRY_AFTER_SECONDS", Integer.class, 1);
    }

    boolean allow(String path, String key, boolean python) {
        if (python) return py.take(key);
        if (path.startsWith("/api/v1/auth/") || path.startsWith("/api/v1/audit/")) return auth.take(key);
        if (path.startsWith("/api/v1/workflow/") || path.startsWith("/api/v1/trace/")) return workflow.take(key);
        if (path.startsWith("/api/v1/notifications")) return notify.take(key);
        return true;
    }

    private record Bucket(long at, double available) {}

    private static final class Group {
        private final Map<String, Bucket> users = new LinkedHashMap<>(64, 0.75f, true);
        private final int rate, burst;

        Group(Environment env, String prefix, int rate, int burst) {
            this.rate = env.getProperty("RL_" + prefix + "_REPLENISH", Integer.class, rate);
            this.burst = env.getProperty("RL_" + prefix + "_BURST", Integer.class, burst);
        }

        synchronized boolean take(String user) {
            long now = System.nanoTime();
            Bucket prev = users.get(user);
            double available = prev == null ? burst
                    : Math.min(burst, prev.available() + (now - prev.at()) / 1e9 * rate);
            if (available < 1) return false;
            users.put(user, new Bucket(now, available - 1));
            if (users.size() > 8192) users.remove(users.keySet().iterator().next());
            return true;
        }
    }
}
