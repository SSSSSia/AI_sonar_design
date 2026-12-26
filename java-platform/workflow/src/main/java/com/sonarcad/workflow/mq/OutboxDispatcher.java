package com.sonarcad.workflow.mq;

import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/** Only broker-confirmed, routed messages are marked sent. A worker validates snapshot ownership. */
@Component
public class OutboxDispatcher {
    private static final Logger log = LoggerFactory.getLogger(OutboxDispatcher.class);
    private final TaskOutbox store;
    private final TaskPublisher publisher;

    public OutboxDispatcher(TaskOutbox store, TaskPublisher publisher) {
        this.store = store;
        this.publisher = publisher;
    }

    @Scheduled(fixedDelayString = "${sonarcad.dispatch.interval-ms:1000}", initialDelay = 3000)
    public void drain() {
        for (int i=0; i<20; i++) {
            var rows = store.claim();
            if (rows.isEmpty()) return;
            var job = rows.get(0);
            Map<String,Object> kwargs = new HashMap<>();
            if (job.review() != null) kwargs.put("review_id",job.review());
            else kwargs.put("input_id",job.input());
            if (job.ir2()!=null) kwargs.put("ir2_id",job.ir2());
            String stage = job.stage().toLowerCase(Locale.ROOT);
            try {
                publisher.sendConfirmed(job.id(), "sonarcad." + stage, "task." + stage, List.of(job.sid()), kwargs);
                store.finish(job);
                log.info("派发已确认 session={} stage={} task={} attempt={}",job.sid(),job.stage(),job.id(),job.attempt());
            } catch (Exception failure) {
                store.defer(job,failure.getClass().getSimpleName());
                log.warn("派发待重试 session={} stage={} task={} attempt={} reason={}",
                    job.sid(),job.stage(),job.id(),job.attempt(),failure.getClass().getSimpleName());
                return;
            }
        }
    }
}
