-- 在一次 ALTER 中扩充 V23 的列级 CHECK，保留已有记忆、外键及每人每项目每类唯一的约束。
ALTER TABLE design_parameter_memories
    DROP CONSTRAINT design_parameter_memories_memory_key_check,
    ADD CONSTRAINT design_parameter_memories_memory_key_check
        CHECK (memory_key IN ('spacing', 'count', 'speed', 'hull_radius', 'hull_length'));
