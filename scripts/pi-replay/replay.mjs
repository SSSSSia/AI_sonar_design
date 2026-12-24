// Offline experiment. Only the Agent loop, tool validation and context hooks run for real.
// The provider emits scripted calls. No provider key, network, CAD tool or database is used.
import { Agent } from "@earendil-works/pi-agent-core";
import { createAssistantMessageEventStream } from "@earendil-works/pi-ai";
import { obj, str } from "@earendil-works/pi-schema";

const name = "lookup_original";
const maxCalls = 2;
const maxTurns = 3;
const emptyUsage = {input:0, output:0, cacheRead:0, cacheWrite:0, totalTokens:0,
  cost:{input:0, output:0, cacheRead:0, cacheWrite:0, total:0}};

export async function replay(steps) {
  // Start after the first graph lookup. IDs and knowledge base are server-side state.
  const pending = new Map([["spacing","阵元间距"], ["count","阵元数"], ["speed","声速"]]);
  const executed = [], requests = [], events = [], blocked = [];
  let reason = "review", turns = 0;
  const tool = {
    name, label: "补查原文", description: "只能补查已有缺项，返回可核对的出处",
    parameters: obj({key: str()}),
    async execute(_id, {key}) {
      const topic = pending.get(key);
      pending.delete(key);
      executed.push({scope: "demo-kb", topic});
      const citation = key === "spacing" ? "D#p1" : "";
      return {
        content: [{type: "text", text: JSON.stringify({key, citation, needsReview:true})}],
        // Full material belongs in a server-side store. Use a sentinel to test the boundary.
        details: {raw: "PRIVATE_RAW".repeat(1500)},
      };
    },
  };
  const agent = new Agent({
    initialState: {tools:[tool], systemPrompt:"根据图谱线索补查原文。缺项键为 spacing、count、speed。"},
    toolExecution: "sequential",
    beforeToolCall({args}) {
      const error = !pending.has(args.key) ? "unknown_or_repeated" :
        executed.length >= maxCalls ? "budget" : null;
      if (error) {
        blocked.push(error);
        return {block:true, reason:error};
      }
    },
    async transformContext(messages) {
      // Preserve every tool call/result pair, discard private tool data and raw error strings.
      return messages.map(m => {
        if (m.role !== "toolResult") return m;
        const {details, ...safe} = m;
        return m.isError ? {...safe, content:[{type:"text", text:"rejected"}]} : safe;
      });
    },
    finishTurn({toolResults}) {
      if (toolResults.some(t => t.isError)) reason = "review";
      else if (toolResults.some(t => JSON.parse(t.content[0].text).citation)) reason = "candidate";
      else if (executed.length >= maxCalls || turns >= maxTurns) reason = "budget";
      else if (toolResults.length) return;
      return {action:"end"};
    },
    streamFn(model, context) {
      requests.push(JSON.stringify(context.messages));
      if (++turns > maxTurns) throw new Error("unexpected provider request");
      const calls = steps[turns-1] || [];
      const stopReason = calls.length ? "toolUse" : "stop";
      const message = {role:"assistant", api:model.api, provider:model.provider, model:model.id,
        usage:emptyUsage, timestamp:Date.now(), stopReason,
        content:calls.length ? calls.map((call, i) => ({type:"toolCall", id:"c"+turns+"-"+i,
          name:call.name ?? name, arguments:call.args ?? {key:call.key}})) :
          [{type:"text", text:"交由人工审阅"}]};
      const stream = createAssistantMessageEventStream();
      stream.push({type:"done", reason:stopReason, message});
      stream.end();
      return stream;
    },
  });
  agent.subscribe(event => events.push(event.type));
  await agent.prompt("查证阵元设计参数");
  if (agent.state.error) throw new Error(agent.state.error);
  return {reason, turns, executed, blocked, requests, events};
}
