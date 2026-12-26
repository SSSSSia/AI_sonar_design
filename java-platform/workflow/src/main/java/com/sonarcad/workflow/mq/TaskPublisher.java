package com.sonarcad.workflow.mq;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageDeliveryMode;
import org.springframework.amqp.rabbit.connection.CorrelationData;
import org.springframework.amqp.core.MessageProperties;
import org.springframework.amqp.core.TopicExchange;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.stereotype.Service;

import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * 任务投递（T1.2，D-05/D-06）：编排层在会话 START 时把任务发到 MQ，
 * py-engine Celery worker 消费。编排层只投递与回收状态，不做算力（A-05）。
 *
 * 消息格式 = Celery protocol v2：
 *   headers: {task, id, lang, retries}；content_type=application/json；
 *   body = [args, kwargs, {callbacks:null, errbacks:null, chain:null, chord:null}]
 * 交换机 sonarcad.task（topic，持久化）；队列与死信声明由 py-engine 侧负责（单一声明方）。
 */
@Service
public class TaskPublisher {

    private static final Logger log = LoggerFactory.getLogger(TaskPublisher.class);
    public static final String EXCHANGE = "sonarcad.task";

    private final RabbitTemplate rabbitTemplate;
    private final ObjectMapper objectMapper = new ObjectMapper();

    private final TaskOutbox outbox;

    public TaskPublisher(RabbitTemplate rabbitTemplate, TaskOutbox outbox) {
        this.rabbitTemplate = rabbitTemplate;
        this.outbox = outbox;
    }

    // The echo diagnostic has no workflow state.
    public void publishEchoTask(String sessionId) {
        sendConfirmed(UUID.randomUUID().toString(),"sonarcad.echo","task.echo",
                List.of(sessionId, "echo:" + sessionId), Map.of());
    }

    public void publishA1Task(String sid) { outbox.enqueue(sid, "A1", null); }
    public void publishA2Task(String sid) { outbox.enqueue(sid, "A2", null); }
    public void publishA3Task(String sid) { outbox.enqueue(sid, "A3", null); }
    public void publishA4Task(String sid) { outbox.enqueue(sid, "A4", null); }
    public void publishA5Task(String sid) { outbox.enqueue(sid, "A5", null); }
    public void publishRework(String sid, String stage, String reviewId) {
        if (!List.of("A1", "A2", "A3").contains(stage) || reviewId == null || reviewId.isBlank())
            throw new IllegalArgumentException("返工裁决无效");
        outbox.enqueue(sid,stage,reviewId);
    }

    void sendConfirmed(String taskId, String taskName, String routingKey, List<Object> args, Map<String, Object> kwargs) {
        try {
            // embed 字段（callbacks/errbacks/chain/chord）按协议为 null，Map.of 不接受 null，用 HashMap
            Map<String, Object> embed = new java.util.HashMap<>();
            embed.put("callbacks", null);
            embed.put("errbacks", null);
            embed.put("chain", null);
            embed.put("chord", null);
            String body = objectMapper.writeValueAsString(List.of(args, kwargs, embed));
            Message message = new Message(body.getBytes(StandardCharsets.UTF_8), new MessageProperties());
            message.getMessageProperties().setContentType(MessageProperties.CONTENT_TYPE_JSON);
            message.getMessageProperties().setContentEncoding(StandardCharsets.UTF_8.name());
            message.getMessageProperties().setDeliveryMode(MessageDeliveryMode.PERSISTENT);
            message.getMessageProperties().setHeader("task", taskName);
            message.getMessageProperties().setHeader("id", taskId);
            message.getMessageProperties().setHeader("lang", "py");
            message.getMessageProperties().setHeader("retries", 0);
            // Attempt-specific correlation allows a delayed ack from a previous connection.
            CorrelationData receipt = new CorrelationData();
            message.getMessageProperties().setMessageId(taskId);
            rabbitTemplate.send(EXCHANGE, routingKey, message, receipt);
            var confirm = receipt.getFuture().get(8, java.util.concurrent.TimeUnit.SECONDS);
            if (!confirm.isAck() || receipt.getReturned() != null)
                throw new IllegalStateException("Broker 未确认路由");
            log.info("任务已投递 task={} id={} routing={}", taskName, taskId, routingKey);
        } catch (Exception e) {
            if (e instanceof InterruptedException) Thread.currentThread().interrupt();
            log.error("MQ 投递失败 task={} id={}", taskName, taskId, e);
            throw new IllegalStateException("MQ 投递失败: " + taskName, e);
        }
    }

    @Configuration
    static class MqConfig {
        @Bean
        TopicExchange sonarcadTaskExchange() {
            return new TopicExchange(EXCHANGE, true, false);
        }
    }
}
