package com.sonarcad.app;

import com.sonarcad.notify.web.InternalPublishController;
import com.sonarcad.workflow.notify.NotifyClient;
import org.apache.ibatis.annotations.Mapper;
import org.mybatis.spring.annotation.MapperScan;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.FullyQualifiedAnnotationBeanNameGenerator;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.crypto.password.PasswordEncoder;

import java.util.LinkedHashMap;

/** One servlet context and one pool. Audit services and mappers keep their module-local names. */
@SpringBootApplication(scanBasePackages = "com.sonarcad",
        exclude = org.springframework.boot.autoconfigure.security.servlet.UserDetailsServiceAutoConfiguration.class,
        nameGenerator = FullyQualifiedAnnotationBeanNameGenerator.class)
@MapperScan(basePackages = "com.sonarcad", annotationClass = Mapper.class,
        nameGenerator = FullyQualifiedAnnotationBeanNameGenerator.class)
@EnableScheduling
public class SonarApplication {
    private static final Logger log = LoggerFactory.getLogger(SonarApplication.class);

    public static void main(String[] args) {
        SpringApplication.run(SonarApplication.class, args);
    }

    @Bean
    PasswordEncoder passwordEncoder() {
        return new BCryptPasswordEncoder();
    }

    @Bean
    ThreadPoolTaskExecutor notificationExecutor() {
        // Keep notifications in submission order and independent of any afterCommit resources.
        var executor = new ThreadPoolTaskExecutor();
        executor.setThreadNamePrefix("sonar-notify-");
        executor.setCorePoolSize(1);
        executor.setMaxPoolSize(1);
        executor.setQueueCapacity(256);
        executor.setWaitForTasksToCompleteOnShutdown(true);
        executor.setAwaitTerminationSeconds(5);
        return executor;
    }

    @Bean
    NotifyClient.LocalPublisher localNotifications(InternalPublishController controller,
            @Qualifier("notificationExecutor") ThreadPoolTaskExecutor executor) {
        return (sid, envelope) -> {
            var copy = new LinkedHashMap<>(envelope);
            executor.execute(() -> {
                try {
                    var response = controller.publish(sid, copy, "workflow-service");
                    if (!response.getStatusCode().is2xxSuccessful()) {
                        log.warn("Local notification rejected session={} status={}", sid, response.getStatusCode());
                    }
                } catch (RuntimeException e) {
                    log.warn("Local notification failed session={}", sid, e);
                }
            });
        };
    }
}
