import { api } from "./api.js";
import { clearChildren, confirmDialog, el, renderSafeMarkdown, showToast, statusBadge } from "./ui.js";

const HIDDEN_REPORT_SECTIONS = new Set(["Events", "Policy", "Audit trail", "Integration branch", "Files on integration"]);
const HIDDEN_META_PREFIXES = ["- Run:", "- Plan version:", "- Worker:", "- Workers:"];

function splitReportMarkdown(markdown) {
  const lines = String(markdown || "").split(/\r?\n/);
  const reportLines = [];
  const fileLines = [];
  let section = "";

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    const secMatch = /^##\s+(.+)$/.exec(trimmed);
    if (secMatch) {
      section = secMatch[1].trim();
      if (section === "Files on integration" || HIDDEN_REPORT_SECTIONS.has(section)) {
        continue;
      }
      reportLines.push(rawLine);
      continue;
    }

    if (section === "Files on integration") {
      if (trimmed) fileLines.push(rawLine);
      continue;
    }

    if (HIDDEN_REPORT_SECTIONS.has(section)) {
      continue;
    }

    if (trimmed.startsWith("# Run report:")) {
      reportLines.push(trimmed.replace(/^# Run report:/, "# Report:"));
      continue;
    }

    if (HIDDEN_META_PREFIXES.some((prefix) => trimmed.startsWith(prefix))) {
      continue;
    }

    if (trimmed.startsWith("- Started:") && trimmed.includes("Finished:")) {
      const fin = trimmed.slice(trimmed.indexOf("Finished:")).trim();
      reportLines.push(`- ${fin}`);
      continue;
    }

    reportLines.push(rawLine);
  }

  return {
    reportMd: reportLines.join("\n").trim() || "# Empty report",
    filesMd: fileLines.join("\n").trim(),
  };
}

export async function renderReportView(container, run, onRefresh) {
  clearChildren(container);
  if (!run) {
    container.appendChild(el("div", { className: "card muted" }, "Select a run to inspect files and release."));
    return;
  }

  const runId = run.id;
  const appLinkSlot = el("span", { className: "row" });
  const launchBtn = el(
    "button",
    {
      className: "btn btn-primary btn-sm",
      type: "button",
      disabled: run.status !== "completed" && run.status !== "released",
      onClick: async () => {
        launchBtn.disabled = true;
        launchBtn.textContent = "Installing & Launching...";
        try {
          const res = await api.launchApp(runId);
          showToast(`Launched at ${res.url}`, "ok");
          await refreshAppStatus();
        } catch (err) {
          showToast(err.message, "bad");
        } finally {
          launchBtn.disabled = run.status !== "completed" && run.status !== "released";
          launchBtn.textContent = "Launch Website";
        }
      },
    },
    "Launch Website"
  );
  const stopBtn = el(
    "button",
    {
      className: "btn btn-sm",
      type: "button",
      style: { display: "none" },
      onClick: async () => {
        try {
          await api.stopApp(runId);
          showToast("Website stopped", "info");
          await refreshAppStatus();
        } catch (err) {
          showToast(err.message, "bad");
        }
      },
    },
    "Stop Website"
  );

  async function refreshAppStatus() {
    try {
      const st = await api.appStatus(runId);
      clearChildren(appLinkSlot);
      if (st.running && st.url) {
        stopBtn.style.display = "";
        appLinkSlot.appendChild(
          el(
            "a",
            {
              className: "badge ok",
              href: st.url,
              target: "_blank",
              rel: "noopener noreferrer",
            },
            `Live: ${st.url}`
          )
        );
      } else {
        stopBtn.style.display = "none";
      }
    } catch {
      stopBtn.style.display = "none";
    }
  }

  const actionsCard = el(
    "div",
    { className: "card row" },
    el("strong", null, `${run.title || runId}`),
    statusBadge(run.status),
    launchBtn,
    stopBtn,
    appLinkSlot,
    el(
      "button",
      {
        className: "btn btn-sm",
        type: "button",
        onClick: async () => {
          try {
            const res = await api.openFolder(runId);
            showToast(`Folder: ${res.path}`, "info");
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Open Project Folder"
    ),
    el(
      "button",
      {
        className: "btn btn-ok btn-sm",
        type: "button",
        disabled: run.status !== "completed",
        onClick: async () => {
          const confirmed = await confirmDialog(
            "Release integration to main?",
            "This fast-forwards main to match the tested integration branch and writes a release audit event.",
            "Release to main",
            false
          );
          if (!confirmed) return;
          try {
            await api.approve(runId, "release");
            const res = await api.release(runId);
            showToast(`Released to main at ${res.commit || "HEAD"}`, "ok");
            if (onRefresh) await onRefresh();
          } catch (err) {
            showToast(err.message, "bad");
          }
        },
      },
      "Release to main"
    )
  );

  const mdCard = el("div", { className: "card stack" });
  const mdBody = el("div", { className: "stack" }, el("div", { className: "muted" }, "Loading report…"));
  mdCard.appendChild(mdBody);

  const filesCard = el("div", { className: "card stack" });
  const filesBody = el("div", { className: "stack" }, el("div", { className: "muted" }, "Loading files…"));
  filesCard.appendChild(el("h3", { className: "card-title" }, "Files on integration"), filesBody);

  container.appendChild(actionsCard);
  container.appendChild(el("div", { className: "mc-grid-two" }, mdCard, filesCard));
  refreshAppStatus();

  try {
    const rep = await api.getReport(runId);
    const { reportMd, filesMd } = splitReportMarkdown(rep.markdown);
    renderSafeMarkdown(mdBody, reportMd);
    if (filesMd) {
      renderSafeMarkdown(filesBody, filesMd);
    } else {
      clearChildren(filesBody);
      filesBody.appendChild(el("div", { className: "muted" }, "No files on integration yet."));
    }
  } catch (err) {
    clearChildren(mdBody);
    mdBody.appendChild(el("div", { className: "muted" }, `Report not generated yet (${err.message}).`));
    clearChildren(filesBody);
    filesBody.appendChild(el("div", { className: "muted" }, "No files yet."));
  }
}
