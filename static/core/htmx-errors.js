document.addEventListener("DOMContentLoaded", function () {
  document.body.addEventListener("htmx:responseError", function (evt) {
    var target = evt.detail.target;
    if (!target) return;
    var msg = "Request failed (" + evt.detail.xhr.status + "). Please retry.";
    if (target.id === "split-preview") {
      target.innerHTML = '<p class="error">' + msg + "</p>";
    } else {
      var banner = document.getElementById("htmx-error");
      if (banner) banner.textContent = msg;
    }
  });
});
