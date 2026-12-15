navigator.mediaDevices.getUserMedia({ audio: true })
  .then(s => { s.getTracks().forEach(t => t.stop()); document.getElementById("s").textContent = "اجازه داده شد. این تب را ببندید."; })
  .catch(e => { document.getElementById("s").textContent = "اجازه داده نشد: " + e.message; });
