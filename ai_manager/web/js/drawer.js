import { api } from "./api.js";
import { agentChip, clearChildren, el, formatClock, showToast, statusBadge } from "./ui.js";

function describeEventClient(record) {
  const etype = String(record?.type || "event");
  const d = record?.data && typeof record.data === "object" ? record.data : {};
  const tid = d.task_id ? `${d.task_id}: ` : "";
  const w = d.worker || d.agent ? ` (${d.worker || d.agent})` : "";

  switch (etype) {
    case "plan_generated":
    case "plan_created":
      return ["ok", etype === "plan_generated" ? "AI plan generated" : "Plan saved", `v${d.version || 1}`];
    case "approval_granted":
      return ["ok", `${d.gate || "plan"} approved`, `v${d.version || 1} by ${record.actor || "user"}`];
    case "task_attempt_started":
      return ["info", `${tid}Attempt #${d.attempt || "?"} started${w}`, `tier=${d.tier || "standard"}`];
    case "worker_finished":
      return [d.status === "ok" ? "ok" : "warn", `${tid}Worker finished (${d.status || "?"})${w}`, d.message || ""];
    case "worker_rate_limited":
      return ["warn", `${tid}Rate limit hit${w}`, d.hint || ""];
    case "worker_failover":
      return ["warn", `${tid}Worker failover`, `${d.from || "?"} -> ${d.to || "?"}`];
    case "zone_check": {
      const ok = "ok" in d ? Boolean(d.ok) : Boolean(d.passed);
      return [ok ? "ok" : "bad", `${tid}File-zone check ${ok ? "clean" : "blocked"}`, ok ? `${d.files_changed || 0} file(s)` : (d.violations || []).join(", ")];
    }
    case "secret_scan": {
      const ok = "ok" in d ? Boolean(d.ok) : Boolean(d.passed);
      return [ok ? "ok" : "bad", `${tid}Secret scan ${ok ? "clean" : "blocked"}`, ok ? "0 leaks" : `${(d.findings || []).length} finding(s)`];
    }
    case "tests_finished":
      return [d.passed ? "ok" : "warn", `${tid}Tests ${d.passed ? "passed" : "failed"}`, d.summary || ""];
    case "merge_rolled_back":
      return ["warn", `${tid}Integration rolled back`, `attempt #${d.attempt || "?"}`];
    case "task_merged":
      return ["ok", `${tid}Merged into integration${w}`, d.commit || ""];
    case "task_failed":
      return ["bad", `${tid}Task failed${w}`, d.reason || ""];
    default:
      return ["info", etype.replace(/_/g, " "), d.task_id ? `task ${d.task_id}` : ""];
  }
}

export async function openTaskDrawer(runId, taskId, agentNames = [], onUpdated = null) {
  const root = document.getElementById("drawer-root");
  if (!root || !runId || !taskId) return;

  clearChildren(root);
  root.appendChild(
    el(
      "div",
      { className: "drawer-panel" },
      el(
        "div",
        { className: "card-header" },
        el("h3", { className: "card-title" }, `Inspecting ${taskId}…`),
        el("button", { className: "btn btn-sm", type: "button", onClick: closeTaskDrawer }, "Close")
      ),
      el("div", { className: "skeleton" }),
      el("div", { className: "skeleton" })
    )
  );
  root.classList.remove("hidden");

  try {
    const detail = await api.getTaskDetail(runId, taskId);
    const task = detail.task;
    const select = el(
      "select",
      { className: "select" },
      el("option", { value: "" }, "(auto)"),
      ...agentNames.map((n) => el("option", { value: n, selected: task.agent === n }, n))
    );
    const saveAgentBtn = el(
      "button",
      {
        className: "btn btn-sm btn-primary",
        type: "button",
        onClick: async () => {
          try {
            await api.setTaskAgent(runId, taskId, select.value || null);
            showToast(`Updated ${taskId} agent`, "ok");
            if (onUpdated) onUpdated();
            openTaskDrawer(runId, taskId, agentNames, onUpdated);
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Pin Agent"
    );

    const eventsList = el("div", { className: "feed-list" });
    for (const ev of detail.events || []) {
      const [sev, title, msg] = describeEventClient(ev);
      eventsList.appendChild(
        el(
          "div",
          { className: "feed-item" },
          el("span", { className: `feed-dot sev-${sev}` }),
          el("span", { className: "muted mono" }, formatClock(ev.ts)),
          el("div", null, el("strong", null, title), msg ? el("div", { className: "muted" }, msg) : null)
        )
      );
    }

    clearChildren(root);
    root.appendChild(
      el(
        "div",
        { className: "drawer-panel" },
        el(
          "div",
          { className: "card-header" },
          el("div", { className: "row" }, el("h3", { className: "card-title" }, `${task.id}: ${task.title}`), statusBadge(task.status)),
          el("button", { className: "btn btn-sm", type: "button", onClick: closeTaskDrawer }, "Close")
        ),
        el("div", { className: "row" }, agentChip(task.agent || "auto"), el("span", { className: "badge" }, `role: ${task.role}`), el("span", { className: "badge" }, `tier: ${task.tier}`), el("span", { className: "badge" }, `attempts: ${task.attempts}`)),
        el("div", { className: "card stack" }, el("strong", null, "Assign Worker Override"), el("div", { className: "row" }, select, saveAgentBtn)),
        el("div", { className: "card stack" }, el("strong", null, "Allowed Zone Paths"), el("div", { className: "mono muted" }, (task.zone || []).join(", "))),
        el("div", { className: "card stack" }, el("strong", null, "Definition of Done"), el("ul", null, (task.definition_of_done || []).map((d) => el("li", null, d)))),
        el("div", { className: "card stack" }, el("strong", null, `Changed Files on branch agent/${task.id}`), detail.diff_files?.length ? el("pre", { className: "raw-log" }, detail.diff_files.join("\n")) : el("div", { className: "muted" }, "No diff commits yet.")),
        el("div", { className: "card stack" }, el("strong", null, "Task Trace Events"), eventsList),
        detail.log_tail ? el("div", { className: "card stack" }, el("strong", null, "Redacted Worker Log Tail"), el("pre", { className: "raw-log" }, detail.log_tail)) : null
      )
    );
  } catch (err) {
    clearChildren(root);
    root.appendChild(
      el(
        "div",
        { className: "drawer-panel" },
        el("div", { className: "card-header" }, el("h3", { className: "card-title" }, `Task ${taskId}`), el("button", { className: "btn btn-sm", type: "button", onClick: closeTaskDrawer }, "Close")),
        el("div", { className: "banner banner-bad" }, err.message)
      )
    );
  }
}

export function closeTaskDrawer() {
  const root = document.getElementById("drawer-root");
  if (!root) return;
  clearChildren(root);
  root.classList.add("hidden");
}
