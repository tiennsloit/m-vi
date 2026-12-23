const { contextBridge, ipcRenderer } = require("electron");

const call = (channel) => (...args) => ipcRenderer.invoke(channel, ...args);

contextBridge.exposeInMainWorld("mvi", {
  getPcs: call("pcs:get"),
  savePc: call("pcs:save"),
  fixTunnel: call("ssh:fixTunnel"),
  install: call("agent:install"),
  status: call("agent:status"),
  services: call("agent:services"),
  add: call("agent:add"),
  stop: call("agent:stop"),
  pause: call("agent:pause"),
  resume: call("agent:resume"),
  pauses: call("agent:pauses"),
  clear: call("agent:clear"),
  saveSchedule: call("agent:schedule"),
  cloudSave: call("cloud:save"),
  cloudLoad: call("cloud:load"),
});
