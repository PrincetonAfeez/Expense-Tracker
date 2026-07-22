(function () {
  const dataEl = document.getElementById("group-members-data");
  if (!dataEl) return;
  const groupMembers = JSON.parse(dataEl.textContent);
  const contextSelect = document.querySelector("#expense-create-form select[name=context]");
  const createForm = document.getElementById("expense-create-form");
  const methodField = document.getElementById("split-method");
  const previewMethod = document.getElementById("preview-split-method");
  const participantsSelect = document.getElementById("preview-participants");
  const sharesInput = document.getElementById("preview-shares");
  const participantsHost = document.getElementById("split-participants");
  const sharesHost = document.getElementById("split-shares");

  function populateParticipants() {
    const ctxId = contextSelect ? contextSelect.value : "";
    participantsSelect.innerHTML = "";
    (groupMembers[ctxId] || []).forEach(([id, username]) => {
      const opt = document.createElement("option");
      opt.value = id;
      opt.textContent = username;
      participantsSelect.appendChild(opt);
    });
  }

  function syncSplitFields() {
    participantsHost.innerHTML = "";
    sharesHost.innerHTML = "";
    methodField.value = previewMethod.value;
    Array.from(participantsSelect.selectedOptions).forEach((o) => {
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = "participants";
      input.value = o.value;
      participantsHost.appendChild(input);
    });
    if (previewMethod.value === "shares" && sharesInput.value.trim()) {
      sharesInput.value
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean)
        .forEach((share) => {
          const input = document.createElement("input");
          input.type = "hidden";
          input.name = "shares";
          input.value = share;
          sharesHost.appendChild(input);
        });
    }
  }

  if (contextSelect) {
    contextSelect.addEventListener("change", populateParticipants);
    populateParticipants();
  }
  createForm.addEventListener("submit", syncSplitFields);
  previewMethod.addEventListener("change", syncSplitFields);
  participantsSelect.addEventListener("change", syncSplitFields);
  sharesInput.addEventListener("input", syncSplitFields);
})();
