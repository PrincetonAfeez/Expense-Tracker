document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("capture-form");
  if (!form) return;
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData();
    fd.append("context", form.context.value);
    fd.append("file", form.file.files[0]);
    const res = await fetch("/api/v1/receipts/", {
      method: "POST",
      body: fd,
      headers: { "X-CSRFToken": form.querySelector("[name=csrfmiddlewaretoken]").value },
    });
    const out = document.getElementById("capture-result");
    out.textContent = res.ok
      ? "Receipt uploaded ✓ (id " + (await res.json()).id + ")"
      : "Upload failed";
  });
});
