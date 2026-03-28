from io import BytesIO

from flask import Flask, jsonify, render_template, request, send_file, after_this_request
from PIL import Image
from PIL import ImageFile
import rawpy
from typing import Dict, Any, Optional, Tuple
import zipfile
import os
import tempfile
import json
try:
    # Optional: enables Pillow to read HEIC/AVIF directly
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIF_AVAILABLE = True
except Exception:
    HEIF_AVAILABLE = False


app = Flask(__name__)
# Allow large batch uploads (adjust if needed).
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024 * 1024  # 10 GB
# Raise form memory ceiling for large multipart payload metadata.
app.config["MAX_FORM_MEMORY_SIZE"] = 50 * 1024 * 1024  # 50 MB

def _detect_file_type(data: bytes) -> Dict[str, Any]:
    # Read enough for most magic checks and ISOBMFF brands
    head = data[:4096]
    hex_head = head[:64].hex()
    info: Dict[str, Any] = {"magic_hex_prefix": hex_head, "inferred_type": "unknown", "details": {}}

    def startswith(b: bytes) -> bool:
        return head.startswith(b)

    # JPEG
    if startswith(b"\xFF\xD8\xFF"):
        info["inferred_type"] = "jpeg"
        info["mime_guess"] = "image/jpeg"
        return info

    # PNG
    if startswith(b"\x89PNG\r\n\x1a\n"):
        info["inferred_type"] = "png"
        info["mime_guess"] = "image/png"
        return info

    # GIF
    if startswith(b"GIF87a") or startswith(b"GIF89a"):
        info["inferred_type"] = "gif"
        info["mime_guess"] = "image/gif"
        return info

    # WebP (RIFF....WEBP)
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        info["inferred_type"] = "webp"
        info["mime_guess"] = "image/webp"
        return info

    # BMP
    if startswith(b"BM"):
        info["inferred_type"] = "bmp"
        info["mime_guess"] = "image/bmp"
        return info

    # TIFF (DNG is TIFF-based)
    if startswith(b"II*\x00") or startswith(b"MM\x00*"):
        # Could be TIFF or DNG (TIFF-based). We will let rawpy decide later.
        info["inferred_type"] = "tiff_or_dng"
        info["mime_guess"] = "image/tiff"
        return info

    # ISOBMFF (HEIC/HEIF/AVIF) ftyp box
    # Structure: 4 bytes size, 4 bytes 'ftyp', then brand e.g., 'heic','heif','mif1','avif'
    if len(head) >= 12 and head[4:8] == b"ftyp":
        major = head[8:12]
        brand = major.decode("latin-1", errors="replace")
        info["details"]["isobmff_brand"] = brand
        if brand in ("heic", "heix", "hevc", "hevx", "mif1"):
            info["inferred_type"] = "heic_heif"
            info["mime_guess"] = "image/heic"
            return info
        if brand in ("avif", "avis"):
            info["inferred_type"] = "avif"
            info["mime_guess"] = "image/avif"
            return info
        info["inferred_type"] = "isobmff_image"
        return info

    return info

def _pillow_parser_recover(data: bytes) -> Image.Image:
    # Incremental parse to salvage truncated/corrupted files when possible
    parser = ImageFile.Parser()
    chunk_size = 64 * 1024
    for i in range(0, len(data), chunk_size):
        parser.feed(data[i:i + chunk_size])
    image = parser.close()
    return image.convert("RGB")


@app.route("/", methods=["GET"])
def index():
    return render_template("index.html")


@app.errorhandler(413)
def payload_too_large(_error):
    return jsonify({
        "error": (
            "Upload is too large for a single batch. "
            "Try fewer files per upload or reduce file sizes."
        )
    }), 413

def _convert_bytes_to_image(filename: str, raw_bytes: bytes, output_format: str, recover_enabled: bool, heif_available: bool) -> Tuple[Optional[Image.Image], Dict[str, Any], Optional[str]]:
    """
    Convert one file's bytes into a Pillow Image using the same logic as single-file route.
    Returns: (image or None, debug_report, last_error)
    """
    file_buffer = BytesIO(raw_bytes)
    magic = _detect_file_type(raw_bytes)
    debug_report: Dict[str, Any] = {
        "filename": filename,
        "size_bytes": len(raw_bytes),
        "output_format": output_format,
        "magic_detection": magic,
        "pipeline": [],
        "recovery": recover_enabled,
    }
    image: Optional[Image.Image] = None
    last_error: Optional[str] = None

    original_name = filename.lower()
    if original_name.endswith(".dng") or magic.get("inferred_type") in ("tiff_or_dng",):
        strategies = [
            {"name": "rawpy.default", "kwargs": dict(use_camera_wb=True, no_auto_bright=False, output_bps=8)},
            {"name": "rawpy.linear_half", "kwargs": dict(use_camera_wb=False, no_auto_bright=True, output_bps=8, half_size=True)},
            {"name": "rawpy.linear_demosaic", "kwargs": dict(use_camera_wb=False, no_auto_bright=True, output_bps=8, demosaic_algorithm=rawpy.DemosaicAlgorithm.LINEAR)},
        ]
        for strat in strategies:
            try:
                file_buffer.seek(0)
                with rawpy.imread(file_buffer) as raw:
                    debug_report["pipeline"].append(strat["name"])
                    rgb = raw.postprocess(**strat["kwargs"])
                image = Image.fromarray(rgb, mode="RGB")
                break
            except Exception as e:
                last_error = str(e)
                debug_report["pipeline"].append(f"{strat['name']}:failed:{last_error}")
                continue
        if image is None:
            try:
                file_buffer.seek(0)
                if recover_enabled:
                    ImageFile.LOAD_TRUNCATED_IMAGES = True
                image = Image.open(file_buffer)
                image.load()
                image = image.convert("RGB")
                debug_report["pipeline"].append("pillow.tiff_fallback")
            except Exception as e:
                last_error = str(e)
                debug_report["pipeline"].append(f"pillow.tiff_fallback:failed:{str(e)}")
                if recover_enabled:
                    try:
                        image = _pillow_parser_recover(raw_bytes)
                        debug_report["pipeline"].append("pillow.parser_recover")
                    except Exception as e2:
                        last_error = str(e2)
                        debug_report["pipeline"].append(f"pillow.parser_recover:failed:{str(e2)}")
    else:
        try:
            if recover_enabled:
                ImageFile.LOAD_TRUNCATED_IMAGES = True
            image = Image.open(file_buffer).convert("RGB")
            debug_report["pipeline"].append(f"pillow.open:{getattr(image, 'format', None)}")
        except Exception as pil_exc:
            last_error = str(pil_exc)
            debug_report["pipeline"].append(f"pillow.open:failed:{str(pil_exc)}")
            if magic.get("inferred_type") in ("heic_heif", "avif", "isobmff_image") and not heif_available:
                pass
            if recover_enabled:
                try:
                    image = _pillow_parser_recover(raw_bytes)
                    debug_report["pipeline"].append("pillow.parser_recover")
                except Exception as e2:
                    last_error = str(e2)
                    debug_report["pipeline"].append(f"pillow.parser_recover:failed:{str(e2)}")

    return image, debug_report, last_error


@app.route("/convert", methods=["POST"])
def convert_dng():
    uploaded = request.files.get("file")
    output_format = (request.form.get("format") or "").lower().strip()
    debug_enabled = request.form.get("debug") in ("1", "true", "on", "yes")
    recover_enabled = request.form.get("recover") in ("1", "true", "on", "yes")

    if not uploaded:
        return jsonify({"error": "No file uploaded.", "debug": {"stage": "pre-validate"}}), 400

    if output_format not in {"jpg", "png"}:
        return jsonify({"error": "Format must be jpg or png.", "debug": {"stage": "pre-validate"}}), 400

    try:
        original_name = uploaded.filename.lower()
        raw_bytes = uploaded.read()
        file_buffer = BytesIO(raw_bytes)
        magic = _detect_file_type(raw_bytes)

        debug_report: Dict[str, Any] = {
            "filename": uploaded.filename,
            "size_bytes": len(raw_bytes),
            "output_format": output_format,
            "magic_detection": magic,
            "pipeline": [],
            "recovery": recover_enabled,
        }

        image = None
        last_error: Optional[str] = None
        if original_name.endswith(".dng") or magic.get("inferred_type") in ("tiff_or_dng",):
            # Try multiple rawpy strategies for robustness
            strategies = [
                {"name": "rawpy.default", "kwargs": dict(use_camera_wb=True, no_auto_bright=False, output_bps=8)},
                {"name": "rawpy.linear_half", "kwargs": dict(use_camera_wb=False, no_auto_bright=True, output_bps=8, half_size=True)},
                {"name": "rawpy.linear_demosaic", "kwargs": dict(use_camera_wb=False, no_auto_bright=True, output_bps=8, demosaic_algorithm=rawpy.DemosaicAlgorithm.LINEAR)},
            ]
            last_exc: Optional[str] = None
            for strat in strategies:
                try:
                    file_buffer.seek(0)
                    with rawpy.imread(file_buffer) as raw:
                        debug_report["pipeline"].append(strat["name"])
                        rgb = raw.postprocess(**strat["kwargs"])
                    image = Image.fromarray(rgb, mode="RGB")
                    break
                except Exception as e:
                    last_exc = str(e)
                    last_error = last_exc
                    debug_report["pipeline"].append(f"{strat['name']}:failed:{last_exc}")
                    continue
            if image is None:
                # Apple/linear DNG files can be TIFF-based but unsupported by libraw.
                # Always attempt a TIFF/Pillow fallback before giving up.
                try:
                    file_buffer.seek(0)
                    if recover_enabled:
                        ImageFile.LOAD_TRUNCATED_IMAGES = True
                    image = Image.open(file_buffer)
                    image.load()
                    image = image.convert("RGB")
                    debug_report["pipeline"].append("pillow.tiff_fallback")
                except Exception as e:
                    last_error = str(e)
                    debug_report["pipeline"].append(f"pillow.tiff_fallback:failed:{str(e)}")
                    if recover_enabled:
                        # final fallback: incremental parser
                        try:
                            image = _pillow_parser_recover(raw_bytes)
                            debug_report["pipeline"].append("pillow.parser_recover")
                        except Exception as e2:
                            last_error = str(e2)
                            debug_report["pipeline"].append(f"pillow.parser_recover:failed:{str(e2)}")
                            raise
        else:
            # For regular image formats (jpg, png, webp, etc.), load with Pillow.
            try:
                if recover_enabled:
                    ImageFile.LOAD_TRUNCATED_IMAGES = True
                image = Image.open(file_buffer).convert("RGB")
                debug_report["pipeline"].append(f"pillow.open:{getattr(image, 'format', None)}")
            except Exception as pil_exc:
                last_error = str(pil_exc)
                debug_report["pipeline"].append(f"pillow.open:failed:{str(pil_exc)}")
                # As a fallback, if it looks like HEIC/AVIF and Pillow lacks a decoder, report clearly
                if magic.get("inferred_type") in ("heic_heif", "avif", "isobmff_image") and not HEIF_AVAILABLE:
                    err = "HEIC/AVIF detected but not supported by current Pillow build. Install pillow-heif."
                    if debug_enabled:
                        return jsonify({"error": err, "debug": debug_report}), 415
                    return jsonify({"error": err}), 415
                if recover_enabled:
                    # Try incremental parser salvage
                    try:
                        image = _pillow_parser_recover(raw_bytes)
                        debug_report["pipeline"].append("pillow.parser_recover")
                    except Exception as e2:
                        last_error = str(e2)
                        debug_report["pipeline"].append(f"pillow.parser_recover:failed:{str(e2)}")
                        raise
                else:
                    raise

        if image is None:
            err = "No decoder could load this file."
            if last_error:
                err = f"{err} Last error: {last_error}"
            if debug_enabled:
                debug_report["result"] = {"success": False}
                return jsonify({"error": err, "debug": debug_report}), 415
            return jsonify({"error": err}), 415

        output = BytesIO()
        if output_format == "jpg":
            image.save(output, format="JPEG", quality=95)
            mimetype = "image/jpeg"
            filename = "converted.jpg"
        else:
            image.save(output, format="PNG")
            mimetype = "image/png"
            filename = "converted.png"

        output.seek(0)
        if debug_enabled:
            debug_report["result"] = {
                "success": True,
                "mimetype": mimetype,
                "suggested_download": filename,
            }
            return jsonify({"debug": debug_report})
        return send_file(output, mimetype=mimetype, as_attachment=True, download_name=filename)
    except Exception as exc:
        fail = {"error": f"Conversion failed: {str(exc)}"}
        if debug_enabled:
            fail["debug"] = {
                "filename": uploaded.filename if uploaded else None,
                "output_format": output_format,
                "note": "See server logs for full traceback if enabled."
            }
        return jsonify(fail), 500

@app.route("/convert-batch", methods=["POST"])
def convert_batch():
    output_format = (request.form.get("format") or "").lower().strip()
    debug_enabled = request.form.get("debug") in ("1", "true", "on", "yes")
    recover_enabled = request.form.get("recover") in ("1", "true", "on", "yes")
    files = request.files.getlist("files")

    if not files:
        return jsonify({"error": "No files uploaded.", "debug": {"stage": "pre-validate"}}), 400
    if output_format not in {"jpg", "png"}:
        return jsonify({"error": "Format must be jpg or png.", "debug": {"stage": "pre-validate"}}), 400

    manifest: Dict[str, Any] = {
        "result": [],
        "output_format": output_format,
        "recover": recover_enabled,
        "debug_requested": debug_enabled,
        "files_count": len(files),
    }
    tmp_zip = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp_zip_path = tmp_zip.name
    tmp_zip.close()
    used_out_names: set[str] = set()
    used_counter = 0
    with zipfile.ZipFile(tmp_zip_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zipf:
        for f in files:
            try:
                raw_bytes = f.read()
                image, dbg, last_err = _convert_bytes_to_image(f.filename, raw_bytes, output_format, recover_enabled, HEIF_AVAILABLE)
                if image is None:
                    entry = {"filename": f.filename, "success": False, "error": "No decoder could load this file."}
                    if last_err:
                        entry["error"] += f" Last error: {last_err}"
                    if debug_enabled:
                        entry["debug"] = dbg
                    manifest["result"].append(entry)
                    continue

                out_io = BytesIO()
                out_name_root, _ = os.path.splitext(os.path.basename(f.filename))
                if output_format == "jpg":
                    image.save(out_io, format="JPEG", quality=95)
                    ext = "jpg"
                else:
                    image.save(out_io, format="PNG")
                    ext = "png"

                candidate = f"{out_name_root}.{ext}"
                if candidate in used_out_names:
                    # Ensure unique names inside the ZIP (prevents zipfile warnings and overwrites).
                    suffix = used_counter + 1
                    while f"{out_name_root}_{suffix}.{ext}" in used_out_names:
                        suffix += 1
                    candidate = f"{out_name_root}_{suffix}.{ext}"
                used_out_names.add(candidate)
                used_counter += 1
                out_name = candidate
                out_io.seek(0)
                zipf.writestr(out_name, out_io.read())
                entry = {"filename": f.filename, "success": True, "output_name": out_name}
                if debug_enabled:
                    entry["debug"] = dbg
                manifest["result"].append(entry)
            except Exception as e:
                manifest["result"].append({"filename": f.filename, "success": False, "error": str(e)})

        # Always include a manifest so you can see what happened even without JSON debug mode.
        zipf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))

    @after_this_request
    def cleanup_temp_zip(response):
        try:
            os.remove(tmp_zip_path)
        except OSError:
            pass
        return response

    return send_file(tmp_zip_path, mimetype="application/zip", as_attachment=True, download_name="converted_images.zip")


if __name__ == "__main__":
    app.run(debug=True, port=3005)
