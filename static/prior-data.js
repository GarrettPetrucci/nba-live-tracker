"use strict";

{
  const dialog = byId("prior-data-dialog");
  const path = byId("prior-data-path");
  const status = byId("prior-data-status");
  const save = byId("save-prior-data");
  const load = byId("load-prior-data");
  const showFolder = byId("open-prior-folder");
  const reopenKey = "nba-live-tracker.prior-data-loaded";

  const backupTime = document.createElement("p");
  backupTime.id = "prior-data-last-backup";
  status.after(backupTime);
  let busy = false;
  async function refreshBackup() {
    const response = await fetch("/api/prior-data", {cache: "no-store"});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail);
    setText(path, data.folder);
    setText(backupTime, data.lastBackupAt ? "Last successful backup: " + new Date(data.lastBackupAt).toLocaleString() : "No successful backup yet.");
    setText(status, data.backupError || data.status || (data.exists ? data.filename + " is ready to load." : "No backup file yet."));
  }
  setInterval(() => {
    if (dialog.open && !busy) refreshBackup().catch(error => setText(status, error.message));
  }, 15000);

  async function openPriorData() {
    if (dialog.open) return;
    dialog.showModal();
    save.disabled = load.disabled = true;
    showFolder.disabled = true;
    setText(path, "");
    setText(status, "Checking the backup folder…");
    try {
      await refreshBackup();
      showFolder.disabled = false;
      save.disabled = load.disabled = false;
    } catch (error) {
      setText(status, error.message || "Could not open the backup folder.");
    }
  }

  async function runPriorData(action) {
    busy = true;
    save.disabled = load.disabled = true;
    setText(status, action === "save" ? "Saving backup…" : "Loading backup…");
    try {
      const response = await fetch("/api/prior-data/" + action, {method: "POST"});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail);
      await refreshBackup();
      if (action === "load") {
        try { sessionStorage.setItem(reopenKey, "1"); } catch { /* Reload still applies the backup. */ }
        location.reload();
      }
    } catch (error) {
      setText(status, error.message || "Could not access the backup file.");
    } finally {
      busy = false;
      save.disabled = load.disabled = false;
    }
  }

  const button = byId("open-prior-data");
  button.hidden = demo;
  button.addEventListener("click", openPriorData);
  showFolder.addEventListener("click", async () => {
    showFolder.disabled = true;
    try {
      const response = await fetch("/api/prior-data/open-folder", {
        method: "POST", headers: {"X-NBA-Tracker-Action": "open-folder"},
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail);
      setText(status, "Opened the Prior Data folder.");
    } catch (error) {
      setText(status, error.message || "Could not open the folder. Copy the path displayed above.");
    } finally {
      showFolder.disabled = false;
    }
  });
  save.addEventListener("click", () => runPriorData("save"));
  load.addEventListener("click", () => runPriorData("load"));
  try {
    if (sessionStorage.getItem(reopenKey)) {
      sessionStorage.removeItem(reopenKey);
      openPriorData();
    }
  } catch { /* The backup controls also work without browser storage. */ }
}
