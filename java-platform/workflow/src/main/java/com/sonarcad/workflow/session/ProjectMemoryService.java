package com.sonarcad.workflow.session;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.BooleanNode;
import com.sonarcad.workflow.session.ProjectMemoryStore.Scope;
import com.sonarcad.workflow.session.ProjectMemoryStore.Slot;
import com.sonarcad.workflow.session.ProjectMemoryStore.Source;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.server.ResponseStatusException;

import java.math.BigDecimal;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.UUID;

/** 个人项目记忆只保存批准来源的引用。读取、替换、新会话采用均重新核验，不自动继承。 */
@Service
@Transactional
public class ProjectMemoryService {
    public record Memory(String id, String projectId, String key, String name, String value, String unit,
                         String sessionId, String sessionTitle, int ir2Version, String updatedAt,
                         Map<String, String> conditions) {
        Map<String, Object> reference() {
            return Map.of("id", id, "key", key, "name", name, "value", value, "unit", unit,
                    "source_session_id", sessionId, "source_ir2_version", ir2Version, "conditions", conditions);
        }
    }
    public record Save(String projectId, String sessionId, int ir2Version, String paramId, String expectedId) {}
    private record Parameter(String key, String name, String value, String unit, Map<String, String> conditions) {}

    private static final ObjectMapper JSON = new ObjectMapper()
            .enable(DeserializationFeature.USE_BIG_DECIMAL_FOR_FLOATS);
    // 统一到 Hz、m/s、m 的十进制位移。参数本身仍保留获批时的单位。
    private static final Map<String, Integer> FREQUENCY = Map.of("hz", 0, "khz", 3, "mhz", 6);
    private static final Map<String, Integer> SPEED = Map.of("m/s", 0);
    private static final Map<String, Integer> LENGTH = Map.of("m", 0, "cm", -2, "mm", -3);
    private final ProjectMemoryStore store;
    private final ProjectVisibilityMapper visibility;
    private final SessionService sessions;

    ProjectMemoryService(ProjectMemoryStore store, ProjectVisibilityMapper visibility, SessionService sessions) {
        this.store = store;
        this.visibility = visibility;
        this.sessions = sessions;
    }

    private static String uuid(String id) {
        if (id == null || !id.matches("(?i)([0-9a-f]{32}|[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12})")) {
            throw new IllegalArgumentException("标识格式错误");
        }
        return id.toLowerCase(Locale.ROOT).replaceFirst(
                "^(.{8})(.{4})(.{4})(.{4})(.{12})$", "$1-$2-$3-$4-$5");
    }

    private Scope scope(String project, String user, boolean admin) {
        var scope = new Scope(UUID.fromString(uuid(user)), UUID.fromString(uuid(project)));
        if ((!admin && !visibility.canSeeProject(scope.project().toString(), scope.user().toString()))
                || !store.active(scope)) {
            throw new ResponseStatusException(HttpStatus.NOT_FOUND, "项目不可用");
        }
        return scope;
    }

    private static ResponseStatusException stale() {
        return new ResponseStatusException(HttpStatus.CONFLICT, "记忆或批准来源已变更，请刷新后重新确认");
    }

    public List<Memory> list(String project, String user, boolean admin) {
        Scope scope = scope(project, user, admin);
        return store.slots(scope, null).stream().map(s -> current(scope, s)).filter(Objects::nonNull).toList();
    }

    public Memory save(Save req, String user, boolean admin) {
        Scope scope = scope(req.projectId(), user, admin);
        if (req.ir2Version() < 1 || req.paramId() == null || !req.paramId().matches("P-[0-9]{3,10}")) {
            throw new IllegalArgumentException("请指定有效的参数编号和版本");
        }
        Source source = store.source(scope, uuid(req.sessionId()));
        if (source == null || req.ir2Version() != source.version()) throw stale();
        Parameter p = approvedParameter(source, req.paramId());
        if (p == null) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "仅可记住已批准、无冲突的明确需求参数");
        }
        Slot old = store.slots(scope, p.key()).stream().findFirst().orElse(null);
        if (req.expectedId() != null) {
            if (old == null || !old.id().equals(uuid(req.expectedId()))) throw stale();
        } else if (old != null && current(scope, old) != null) {
            throw stale(); // 已失效的隐藏记录可以重新保存，仍有效的值必须显式替换。
        }
        if (old != null && !store.remove(scope, old.id())) throw stale();
        Slot saved = store.insert(scope, source, p.key(), req.paramId());
        if (saved == null) throw stale();
        return memory(scope, saved, source, p);
    }

    public void forget(String project, String id, String user, boolean admin) {
        if (!store.remove(scope(project, user, admin), uuid(id))) throw stale();
    }

    public DesignSessionEntity createSession(String project, String title, String requirement, List<String> kbIds,
                                              List<AttachmentRef> attachments, String user, boolean admin,
                                              List<String> ids) {
        if (requirement == null || requirement.isBlank()) throw new IllegalArgumentException("采用记忆时请填写本次需求");
        if (ids.size() > 5) throw new IllegalArgumentException("最多采用 5 项记忆");
        var requested = ids.stream().map(ProjectMemoryService::uuid).distinct().toList();
        if (requested.size() != ids.size()) throw new IllegalArgumentException("不能重复采用相同记忆");
        var selected = list(project, user, admin).stream().filter(m -> requested.contains(m.id())).toList();
        if (selected.size() != ids.size()) throw stale();
        return sessions.create(project, title, requirement, kbIds, attachments, user, selected);
    }

    private Memory current(Scope scope, Slot slot) {
        Source source = store.source(scope, slot.session());
        if (source == null || !slot.review().equals(source.review()) || !slot.snapshot().equals(source.snapshot())) {
            return null;
        }
        Parameter p = approvedParameter(source, slot.param());
        return p == null || !p.key().equals(slot.key()) ? null : memory(scope, slot, source, p);
    }

    private static Memory memory(Scope scope, Slot slot, Source source, Parameter p) {
        return new Memory(slot.id(), scope.project().toString(), p.key(), p.name(), p.value(), p.unit(),
                source.session(), source.title(), source.version(), slot.updatedAt(), p.conditions());
    }

    private static String key(JsonNode p) {
        return switch (p.path("name").asText().trim().toLowerCase(Locale.ROOT)) {
            case "阵元间距", "间距", "spacing", "d_spacing" -> "spacing";
            case "阵元数", "阵元数目", "阵元总数", "总阵元数", "阵元数量", "声阵规模", "elements", "n_elements" -> "count";
            case "声速", "sound_speed" -> "speed";
            case "主体半径" -> "hull_radius";
            case "主体耐压段长度" -> "hull_length";
            case "工作频率", "中心频率", "频率", "frequency", "working_frequency", "center_frequency" -> "frequency";
            case "工作深度", "设计深度", "working_depth", "design_depth" -> "depth";
            default -> "";
        };
    }

    // 同名（含别名）、重复编号、待核对或非明确需求均不能作为取值或工况。
    private static Map<String, JsonNode> explicitRows(JsonNode ir2) {
        Map<String, JsonNode> rows = new HashMap<>();
        Map<String, String> keysById = new HashMap<>();
        Set<String> excluded = new HashSet<>();
        for (JsonNode p : ir2.path("parameters")) {
            String key = key(p);
            String id = p.path("id").asText("");
            if (!id.isEmpty()) {
                String previous = keysById.putIfAbsent(id, key);
                if (previous != null) {
                    excluded.add(previous);
                    excluded.add(key);
                }
            }
            if (key.isEmpty()) continue;
            // 旧版 IR2 没有 explicit 标记，仍以明确需求的来源二元组为准。
            if (rows.putIfAbsent(key, p) != null || !"IR1.objectives".equals(p.path("source_ref").asText())
                    || !"estimated".equals(p.path("source_type").asText())
                    || (p.has("explicit") && !BooleanNode.TRUE.equals(p.get("explicit")))) {
                excluded.add(key);
            }
        }
        for (JsonNode review : ir2.path("parameter_reviews")) excluded.add(key(review));
        rows.keySet().removeAll(excluded);
        return rows;
    }

    private static String decimal(JsonNode value, int shift) {
        BigDecimal number;
        if (value.isNumber()) {
            number = value.decimalValue();
        } else {
            String raw = value.asText("").trim();
            if (!raw.matches("[0-9]{1,16}(\\.[0-9]{1,16})?")) return null;
            number = new BigDecimal(raw);
        }
        number = number.stripTrailingZeros().scaleByPowerOfTen(shift);
        if (number.signum() <= 0 || number.scale() > 16 || (long) number.precision() - number.scale() > 16) {
            return null;
        }
        return number.toPlainString();
    }

    private static void addCondition(Map<String, String> out, JsonNode row, String field,
                                     Map<String, Integer> shifts) {
        if (row == null) return;
        String unit = row.path("unit").asText("").trim();
        Integer shift = shifts.get(field.equals("frequency_hz") ? unit.toLowerCase(Locale.ROOT) : unit);
        if (shift == null) return;
        String value = decimal(row.path("value"), shift);
        if (value != null) out.put(field, value);
    }

    // 只投影核验过的 IR2 结构化字段，不读取会话标题、需求正文、推导或其他记忆。
    private static Map<String, String> conditions(JsonNode ir2, Map<String, JsonNode> rows, String key) {
        Map<String, String> out = new HashMap<>();
        String device = ir2.path("device_type").isTextual() ? ir2.get("device_type").asText().strip() : "";
        if (device.matches("[\\p{L}\\p{N} ._/·()（）-]{1,64}") && device.codePoints().anyMatch(Character::isLetterOrDigit)) {
            out.put("device_type", device);
        }
        addCondition(out, rows.get("frequency"), "frequency_hz", FREQUENCY);
        addCondition(out, rows.get("depth"), "depth_m", LENGTH);
        if (!key.equals("speed")) addCondition(out, rows.get("speed"), "sound_speed_mps", SPEED);
        return Map.copyOf(out);
    }

    private static Parameter approvedParameter(Source source, String paramId) {
        try {
            JsonNode metadata = JSON.readTree(source.metadata());
            JsonNode entry = metadata.path("snapshot_combo").path("IR2");
            JsonNode policy = metadata.path("combo_policy");
            if (!entry.path("valid").isBoolean() || !entry.path("valid").asBoolean()
                    || !source.snapshot().equals(uuid(entry.path("snapshot_id").asText()))
                    || !entry.path("version").isInt() || entry.path("version").asInt() != source.version()
                    || !ReviewService.sha256Hex(source.content()).equals(entry.path("content_sha256").asText())
                    || !policy.path("exception").isNull()
                    || !Set.of("pass", "incomplete").contains(policy.path("ir4_overall").asText())) return null;
            JsonNode ir2 = JSON.readTree(source.content());
            if (!ir2.path("parameters").isArray()) return null;
            Map<String, JsonNode> rows = explicitRows(ir2);
            JsonNode target = rows.values().stream().filter(p -> paramId.equals(p.path("id").asText()))
                    .findFirst().orElse(null);
            if (target == null) return null;
            String key = key(target);
            String value = decimal(target.path("value"), 0);
            if (value == null) return null;
            String unit = target.path("unit").asText("").trim();
            Map<String, String> conditions = conditions(ir2, rows, key);
            boolean towfish = conditions.getOrDefault("device_type", "").contains("拖鱼");
            String name = switch (key) {
                case "spacing" -> LENGTH.containsKey(unit) ? "阵元间距" : null;
                case "count" -> !value.contains(".") && Set.of("-", "", "个").contains(unit) ? "阵元数" : null;
                case "speed" -> SPEED.containsKey(unit) ? "声速" : null;
                case "hull_radius" -> towfish && LENGTH.containsKey(unit) ? "主体半径" : null;
                case "hull_length" -> towfish && LENGTH.containsKey(unit) ? "主体耐压段长度" : null;
                default -> null;
            };
            return name == null ? null : new Parameter(key, name, value, key.equals("count") ? "-" : unit, conditions);
        } catch (JsonProcessingException | IllegalArgumentException e) {
            return null; // 历史记录缺少组合凭证或内容格式异常时不加载。
        }
    }
}
