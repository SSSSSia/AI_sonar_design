package com.sonarcad.app.edge;

import com.sonarcad.auth.security.JwtService;
import jakarta.servlet.DispatcherType;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.env.Environment;
import org.springframework.http.HttpMethod;
import org.springframework.security.config.annotation.method.configuration.EnableMethodSecurity;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.annotation.web.configuration.EnableWebSecurity;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.web.SecurityFilterChain;
import org.springframework.security.web.authentication.UsernamePasswordAuthenticationFilter;

@Configuration(proxyBeanMethods = false)
@EnableWebSecurity
@EnableMethodSecurity
class EdgeSecurity {
    @Bean
    SecurityFilterChain apiSecurity(HttpSecurity http, JwtService jwt, PythonProxy proxy,
                                    Environment environment,
                                    @Value("${SONAR_INTERNAL_TOKEN:}") String serviceToken) throws Exception {
        // 仅注册在 Security 内，避免 Servlet 容器二次执行。
        var edge = new EdgeAccessFilter(jwt, serviceToken, new EdgeRateLimiter(environment), proxy);
        return http.csrf(c -> c.disable())
                .requestCache(c -> c.disable())
                .logout(c -> c.disable())
                .sessionManagement(c -> c.sessionCreationPolicy(SessionCreationPolicy.STATELESS))
                .addFilterBefore(edge, UsernamePasswordAuthenticationFilter.class)
                .authorizeHttpRequests(c -> c
                        .dispatcherTypeMatchers(DispatcherType.ERROR).permitAll()
                        .requestMatchers(HttpMethod.POST, "/api/v1/auth/login").permitAll()
                        // WebSocket 在 WsConfig 的握手拦截器校验 JWT、来源与会话可见性。
                        .requestMatchers(HttpMethod.GET, "/ws/api/v1/ws/sessions/*",
                                "/actuator/health", "/actuator/health/**", "/actuator/prometheus").permitAll()
                        .requestMatchers("/internal/**").hasRole("internal")
                        .requestMatchers("/api/v1/**").authenticated()
                        .anyRequest().denyAll())
                .exceptionHandling(c -> c
                        .authenticationEntryPoint((req, res, ex) -> EdgeAccessFilter.error(res, 401, "请先登录", 0))
                        .accessDeniedHandler((req, res, ex) -> EdgeAccessFilter.error(res, 403, "无权执行该操作", 0)))
                .build();
    }
}
