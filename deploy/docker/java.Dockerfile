# 构建：docker build -f deploy/docker/java.Dockerfile .（上下文 = 仓库根）
FROM maven:3.9-eclipse-temurin-17 AS build
WORKDIR /src

# app 直接编译四个业务模块源码，使用统一的 servlet 接入层与 Flyway 迁移。
COPY java-platform/pom.xml ./pom.xml
COPY java-platform/app/pom.xml ./app/pom.xml
COPY java-platform/app/src/main/ ./app/src/main/
COPY java-platform/auth/src/main/java/ ./auth/src/main/java/
COPY java-platform/workflow/src/main/java/ ./workflow/src/main/java/
COPY java-platform/biz/src/main/ ./biz/src/main/
COPY java-platform/notify/src/main/java/ ./notify/src/main/java/
RUN --mount=type=cache,target=/root/.m2 mvn -B -q -f app/pom.xml -Dmaven.test.skip=true package

FROM eclipse-temurin:17-jre
WORKDIR /app
COPY --from=build /src/app/target/app-*.jar ./app.jar
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["sh", "-ec", ": \"${SONAR_INTERNAL_TOKEN:?Missing SONAR_INTERNAL_TOKEN}\"; exec java -jar /app/app.jar"]
