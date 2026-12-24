import test from "node:test";
import assert from "node:assert/strict";
import { replay } from "./replay.mjs";

test("图谱线索只触发查证，拿到出处即停，不能执行下一轮", async () => {
  const r = await replay([[{key:"spacing"}], [{name:"approve"}]]);
  assert.deepEqual(r.executed, [{scope:"demo-kb", topic:"阵元间距"}]);
  assert.equal(r.turns, 1);
  assert.equal(r.reason, "candidate");
  assert.ok(r.events.includes("tool_execution_start"));
  assert.equal(r.events.at(-1), "agent_end");
});
test("无出处继续，不回传原始材料，达到预算即停", async () => {
  const r = await replay([[{key:"count"}],[{key:"speed"}],[{key:"spacing"}]]);
  assert.equal(r.turns, 2);
  assert.equal(r.executed.length, 2);
  assert.equal(r.reason, "budget");
  assert.match(r.requests[1], /needsReview/);
  assert.doesNotMatch(r.requests[1], /PRIVATE_RAW/);
});
test("同一批发起多个工具也必须逐次限额", async () => {
  const r = await replay([[{key:"count"}, {key:"speed"}, {key:"spacing"}]]);
  assert.deepEqual(r.blocked, ["budget"]);
  assert.equal(r.executed.length, 2);
  assert.equal(r.reason,"review");
});
test("重复补查拦截并交还人工审阅", async () => {
  const r = await replay([[{key:"count"}],[{key:"count"}]]);
  assert.deepEqual(r.blocked, ["unknown_or_repeated"]);
  assert.equal(r.executed.length,1);
  assert.equal(r.reason,"review");
});
for (const call of [{name:"approve"}, {key:"other"}, {args:{key:"count", scope:"other"}}]) {
  test("未授权工具、任务或知识库不可选 " + JSON.stringify(call), async () => {
    const r = await replay([[call]]);
    assert.equal(r.executed.length,0);
    assert.equal(r.turns,1);
    assert.equal(r.reason,"review");
  });
}
