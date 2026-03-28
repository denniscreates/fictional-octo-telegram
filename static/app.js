const form = document.getElementById("convert-form");
const statusEl = document.getElementById("status");
const submitBtn = document.getElementById("submit-btn");
const debugCheckbox = document.getElementById("debug");
const debugOutput = document.getElementById("debug-output");
const recoverCheckbox = document.getElementById("recover");
const dropzone = document.getElementById("dropzone");
const fileInput = document.getElementById("file");
const fileList = document.getElementById("file-list");
let selectedFiles = [];

function setInputFiles(files) {
  try {
    // Works in Chromium-based browsers
    fileInput.files = files;
    return;
  } catch (_) {
    // Fallback for environments where direct assignment is blocked
  }
  try {
    const dt = new DataTransfer();
    Array.from(files).forEach((f) => dt.items.add(f));
    fileInput.files = dt.files;
  } catch (_) {
    // Keep selectedFiles state as the final fallback
  }
}

function renderFileList(files) {
  fileList.innerHTML = "";
  Array.from(files).forEach(f => {
    const item = document.createElement("div");
    item.className = "item";
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = `${Math.ceil(f.size / 1024)} KB`;
    item.textContent = f.name + " ";
    item.appendChild(badge);
    fileList.appendChild(item);
  });
}

dropzone.addEventListener("click", () => fileInput.click());
dropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  dropzone.classList.add("dragover");
});
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone.classList.remove("dragover");
  const dt = e.dataTransfer;
  if (dt?.files?.length) {
    selectedFiles = Array.from(dt.files);
    setInputFiles(dt.files);
    renderFileList(selectedFiles);
  }
});
fileInput.addEventListener("change", () => {
  selectedFiles = Array.from(fileInput.files || []);
  renderFileList(selectedFiles);
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  statusEl.textContent = "";
  debugOutput.style.display = "none";
  debugOutput.textContent = "";
  submitBtn.disabled = true;
  submitBtn.textContent = "Converting...";

  try {
    const formData = new FormData();
    if (!selectedFiles.length) {
      throw new Error("Please choose at least one image file.");
    }
    // append multiple selected files
    for (const f of selectedFiles) {
      formData.append("files", f, f.name);
    }
    formData.set("format", document.getElementById("format").value);
    if (debugCheckbox.checked) {
      formData.set("debug", "1");
    } else {
      formData.delete("debug");
    }
    if (recoverCheckbox.checked) {
      formData.set("recover", "1");
    } else {
      formData.delete("recover");
    }
    const isBatch = selectedFiles.length > 1;
    const endpoint = isBatch ? "/convert-batch" : "/convert";

    // For batches, always use native form submit so the browser streams the ZIP reliably (avoids "Failed to fetch").
    if (isBatch) {
      if (!fileInput.files?.length && selectedFiles.length) {
        try {
          const dt = new DataTransfer();
          selectedFiles.forEach((f) => dt.items.add(f));
          fileInput.files = dt.files;
        } catch (_) {
          // If the browser blocks setting input.files, we still submit using selectedFiles state
          // (but native upload will depend on the original picker/drop filling input.files).
        }
      }
      form.action = "/convert-batch";
      form.method = "POST";
      form.enctype = "multipart/form-data";
      statusEl.textContent = "Uploading and preparing ZIP download...";
      form.submit();
      return;
    }

    if (!isBatch && selectedFiles[0]) {
      // single-file field name for backward-compat
      formData.delete("files");
      formData.set("file", selectedFiles[0], selectedFiles[0].name);
    }

    const response = await fetch(endpoint, {
      method: "POST",
      body: formData
    });

    const isJson = response.headers.get("content-type")?.includes("application/json");
    if (!response.ok && !isJson) {
      let message = "Conversion failed.";
      try {
        const data = await response.json();
        if (data.error) message = data.error;
      } catch (_) {
        // keep default message
      }
      throw new Error(message);
    }

    if (isJson) {
      const data = await response.json();
      debugOutput.textContent = JSON.stringify(data, null, 2);
      debugOutput.style.display = "block";
      if (response.ok && data?.debug?.result?.success) {
        statusEl.textContent = "Success (debug mode). See details below.";
      } else if (response.ok && data?.batch_debug) {
        statusEl.textContent = "Batch success (debug mode). See details below.";
      } else {
        statusEl.textContent = data.error ? `Error: ${data.error}` : "See debug details below.";
      }
      return;
    }

    {
      const blob = await response.blob();
      const selectedFormat = formData.get("format");
      const isZip = response.headers.get("content-type")?.includes("application/zip");
      const fileName = isZip ? "converted_images.zip" : `converted.${selectedFormat}`;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = fileName;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      statusEl.textContent = "Done. Your file(s) were downloaded.";
    }
  } catch (error) {
    const raw = error?.message || "Something went wrong.";
    statusEl.textContent = raw === "Failed to fetch"
      ? "Upload failed (network/body too large). Try smaller batches like 30-60 files."
      : raw;
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = "Convert";
  }
});
