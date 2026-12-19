#!/usr/bin/env node
"use strict";

/** 演示插件（Node.js 子进程形式）。
 *
 * 实现子进程线协议（vtsp/subprocess/protocol.py）：
 * 1. stdin 首帧为模式帧 {"mode":"plugin"}；
 * 2. stdout 输出 ready 通知帧后进入双向 JSON-RPC；
 * 3. 父进程调用 load/unload；load 时注册示例扩展并订阅动画事件；
 * 4. 父进程推送 event/ModelAnimationEvent 通知，经 stderr 输出（协议外通道）。
 */

const readline = require("node:readline");

const rl = readline.createInterface({ input: process.stdin, terminal: false });
let nextId = 0;
const pending = new Map();
const eventHandlers = new Map();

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

async function load() {
  await call("context/register_extension", {
    key: "demo_plugin:hello",
    obj: { hello: "demo_plugin" },
  });
  eventHandlers.set("ModelAnimationEvent", (data) => {
    process.stderr.write(
      "动画事件: " + data.animationEventType + " " + data.animationName + "\n"
    );
  });
  await call("context/subscribe_event", { event_name: "ModelAnimationEvent" });
  return { ok: true, name: "demo_plugin" };
}

async function unload() {
  eventHandlers.delete("ModelAnimationEvent");
  return { ok: true };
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
    if (
      typeof frame.method === "string" &&
      frame.method.startsWith("event/")
    ) {
      const handler = eventHandlers.get(frame.method.slice(6));
      if (handler) handler(frame.params);
      return;
    }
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
  if (frame.method === "load") return load();
  if (frame.method === "unload") return unload();
  throw new Error("未知方法: " + frame.method);
}

rl.once("line", (line) => {
  let mode = null;
  try {
    mode = JSON.parse(line).mode;
  } catch {
    // 忽略解析失败，按无效模式处理
  }
  if (mode !== "plugin") {
    process.stderr.write("模式帧无效（需 plugin）: " + line + "\n");
    process.exit(2);
  }
  rl.on("line", handleLine);
  send({ jsonrpc: "2.0", id: null, result: { ready: true } });
});
rl.on("close", () => process.exit(0));