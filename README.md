# Image to JPG/PNG Website Converter

Simple Flask web app that lets you upload image files (including `.dng`) and convert them to `.jpg` or `.png`.

## Requirements

- Python 3.10+

## Setup (Windows PowerShell)

```powershell
cd "C:\Users\denis\Downloads\DNG FILE OPENER"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python app.py
```

Then open: <http://127.0.0.1:5000>

## Notes

- The converter runs on your machine (local server).
- Non-image files are not supported.
- Some DNG files may fail if they use unsupported camera/raw formats.
