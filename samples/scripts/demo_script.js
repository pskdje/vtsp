#!/usr/bin/env node
"use strict";

/** 演示行动编排脚本（Node.js 子进程形式）。
 *
 * 实现子进程线协议（vtsp/subprocess/protocol.py）：
 * 1. stdin 首帧为模式帧 {"mode":"script"}；
 * 2. stdout 输出 ready 通知帧后进入双向 JSON-RPC；
 * 3. 父进程调用 run 方法，脚本经 context/* 方法有限访问上下文。
 */

const readline = require("node:readline");

const rl = readline.createInterface({ input: process.stdin, terminal: false });
let nextId = 0;
const pending = new Map();

function send(frame) {
  process.stdout.write(JSON.stringify(frame) + "\n");
}

function call(method, params) {
  return new Promise((resolve, reject) => {
    const id = ++nextId;
    pending.set(id, { resolve, reject });
    const frame = { jsonrpc: "2.0", id, method };
    if (params !== undefined) frame.params = params;
    send(frame);
  });
}

async function run() {
  const snapshot = await call("context/get_snapshot", {
    names: ["MouthSmile"],
  });
  const ok = await call("context/set_parameters", {
    items: [{ name: "MouthSmile", value: 0.5, weight: 1.0 }],
  });
  if (ok) {
    await call("context/return_parameters", { names: ["MouthSmile"] });
  }
  const animations = await call("context/get_animations");
  const expressions = await call("context/get_expressions");
  return { ok: true, result: { snapshot, set: ok, animations, expressions } };
}

function handleLine(line) {
  let frame;
  try {
    frame = JSON.parse(line);
  } catch {
    return;
  }
  if (!frame || typeof frame !== "object") return;
  if ("method" in frame) {
    if (frame.id === undefined || frame.id === null) return;
    Promise.resolve(dispatch(frame)).then(
      (result) => send({ jsonrpc: "2.0", id: frame.id, result }),
      (err) =>
        send({
          jsonrpc: "2.0",
          id: frame.id,
          error: {
            code: -32603,
            message: err && err.message ? err.message : String(err),
          },
        })
    );
    return;
  }
  const entry = pending.get(frame.id);
  if (!entry) return;
  pending.delete(frame.id);
  if (frame.error) {
    entry.reject(new Error(frame.error.message || "RPC 错误"));
  } else {
    entry.resolve(frame.result);
  }
}

function dispatch(frame) {
  if (frame.method === "run") return run();
  throw new Error("未知方法: " + frame.method);
}

rl.once("line", (line) => {
  let mode = null;
  try {
    mode = JSON.parse(line).mode;
  } catch {
    // 忽略解析失败，按无效模式处理
  }
  if (mode !== "script") {
    process.stderr.write("模式帧无效（需 script）: " + line + "\n");
    process.exit(2);
  }
  rl.on("line", handleLine);
  send({ jsonrpc: "2.0", id: null, result: { ready: true } });
});
rl.on("close", () => process.exit(0));