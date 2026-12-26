package com.sonarcad.biz.member;

import org.apache.ibatis.annotations.Delete;
import org.apache.ibatis.annotations.Insert;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;

import java.util.List;
import java.util.Map;

/**
 * 项目成员 Mapper（T13.4，表 project_members 由本服务 Flyway V18 建）。
 * 列表联 users 取显示名（biz 侧无用户管理 API，读库即可）。
 */
@Mapper
public interface ProjectMemberMapper {

    // V18 only backfilled the then-current projects. Include new owners even without a
    // membership row and avoid duplicates when an old owner row is also present.
    @Select("""
            SELECT m.user_id, m.role, m.created_at, u.username, u.display_name
            FROM (
                SELECT owner_id AS user_id, 'owner' AS role, created_at
                FROM projects WHERE id = #{projectId}::uuid AND owner_id IS NOT NULL
                UNION ALL
                SELECT pm.user_id, 'member' AS role, pm.created_at
                FROM project_members pm JOIN projects p ON p.id = pm.project_id
                WHERE pm.project_id = #{projectId}::uuid AND p.owner_id IS DISTINCT FROM pm.user_id
            ) m LEFT JOIN users u ON u.id = m.user_id
            ORDER BY m.created_at, m.user_id
            """)
    List<Map<String, Object>> listForProject(@Param("projectId") String projectId);

    @Select("""
            SELECT CASE WHEN p.owner_id = #{userId}::uuid THEN 'owner'
                        WHEN pm.user_id IS NOT NULL THEN 'member' END
            FROM projects p LEFT JOIN project_members pm
              ON pm.project_id = p.id AND pm.user_id = #{userId}::uuid
            WHERE p.id = #{projectId}::uuid
            """)
    String memberRole(@Param("projectId") String projectId, @Param("userId") String userId);

    @Select("SELECT u.id FROM users u WHERE u.username = #{username}")
    String findUserIdByUsername(@Param("username") String username);

    @Insert("""
            INSERT INTO project_members (project_id, user_id, role)
            SELECT id, #{userId}::uuid, 'member' FROM projects
            WHERE id = #{projectId}::uuid AND owner_id IS DISTINCT FROM #{userId}::uuid
            ON CONFLICT (project_id, user_id) DO NOTHING
            """)
    int addMember(@Param("projectId") String projectId, @Param("userId") String userId);

    @Delete("""
            DELETE FROM project_members WHERE project_id = #{projectId}::uuid AND user_id = #{userId}::uuid
            AND NOT EXISTS (SELECT 1 FROM projects WHERE id = #{projectId}::uuid AND owner_id = #{userId}::uuid)
            """)
    int deleteMember(@Param("projectId") String projectId, @Param("userId") String userId);

    @Delete("DELETE FROM project_members WHERE project_id = #{projectId}")
    int deleteAllForProject(@Param("projectId") String projectId);
}
