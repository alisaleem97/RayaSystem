import os
import re
import base64
import json
import requests
import traceback
from fastapi.templating import Jinja2Templates
from playwright.sync_api import sync_playwright

# Setup Jinja2 to point to your templates folder
templates = Jinja2Templates(directory="templates")

# =============================================================
# ⚡ STATIC ASSET CACHE — read CSS/fonts from disk only once
# =============================================================
_static_cache = {}

def _get_cached_asset(path, mode="r"):
    if path not in _static_cache:
        if os.path.exists(path):
            with open(path, mode, encoding="utf-8" if mode == "r" else None) as f:
                _static_cache[path] = f.read()
        else:
            _static_cache[path] = None
    return _static_cache[path]

def _get_tailwind_css():
    return _get_cached_asset("static/tailwind.min.css", "r")

def _get_fonts_css_with_embedded_fonts():
    cache_key = "__fonts_css_embedded__"
    if cache_key in _static_cache:
        return _static_cache[cache_key]

    fonts_css = _get_cached_asset("static/vendor/fonts/fonts.css", "r")
    if not fonts_css:
        _static_cache[cache_key] = None
        return None

    urls = set(re.findall(r"url\('(/static/vendor/fonts/[^']+)'\)", fonts_css))
    for url_path in urls:
        local_path = url_path.lstrip('/')
        if os.path.exists(local_path):
            with open(local_path, "rb") as font_file:
                b64 = base64.b64encode(font_file.read()).decode('utf-8')
                fonts_css = fonts_css.replace(f"url('{url_path}')", f"url('data:font/truetype;base64,{b64}')")

    _static_cache[cache_key] = fonts_css
    return fonts_css

def _get_alfont_b64():
    cache_key = "__alfont_b64__"
    if cache_key in _static_cache:
        return _static_cache[cache_key]

    alfont_path = "uploads/alfont_com_FormaDJRArabicDeck-Bold-Testing.otf"
    if os.path.exists(alfont_path):
        with open(alfont_path, "rb") as f:
            _static_cache[cache_key] = base64.b64encode(f.read()).decode('utf-8')
    else:
        _static_cache[cache_key] = None
    return _static_cache[cache_key]


def send_whatsapp_pdf(phone_number, pdf_bytes, filename, caption, lab_info_dict, visit_id=None):
    """Queues the generated PDF for sending via UltraMsg API using dynamic database credentials."""
    try:
        from database import engine
        from sqlmodel import Session
        from app.models.lab import WhatsAppQueue
        
        # Dynamically fetch from the LabInfo dictionary
        instance_id = lab_info_dict.get("whatsapp_api", "") if lab_info_dict else ""
        token = lab_info_dict.get("whatsapp_token", "") if lab_info_dict else ""
        
        # If no credentials exist in the database, abort and return a clear error
        if not instance_id or not token:
            print("⚠️ UltraMsg credentials missing from LabInfo database.")
            return {"status": "error", "message": "WhatsApp API credentials are not configured in settings."}

        clean_phone = phone_number.replace("+", "")

        # Convert PDF bytes to Base64
        encoded_string = base64.b64encode(pdf_bytes).decode('utf-8')
        document_data = f"data:application/pdf;base64,{encoded_string}"

        payload_dict = {
            'type': 'pdf',
            'to': clean_phone,
            'filename': filename,
            'document': document_data,
            'caption': caption
        }

        with Session(engine) as session:
            queue_item = WhatsAppQueue(
                visit_id=str(visit_id) if visit_id else None,
                payload=json.dumps(payload_dict),
                status="pending"
            )
            session.add(queue_item)
            session.commit()
            
        print("✅ WhatsApp PDF queued successfully!")
        return {"status": "queued"}
        
    except Exception as e:
        print(f"WhatsApp PDF queueing failed: {e}")
        traceback.print_exc()
        return {"status": "error", "message": str(e)}

def send_whatsapp_text(phone_number, message_text, lab_info_dict, visit_id=None):
    """Queues a WhatsApp text message via UltraMsg API."""
    try:
        from database import engine
        from sqlmodel import Session
        from app.models.lab import WhatsAppQueue
        
        instance_id = lab_info_dict.get("whatsapp_api", "") if lab_info_dict else ""
        token = lab_info_dict.get("whatsapp_token", "") if lab_info_dict else ""
        
        if not instance_id or not token:
            return {"status": "error", "message": "WhatsApp API credentials are not configured."}

        clean_phone = phone_number.replace("+", "")
        
        payload_dict = {
            'type': 'text',
            'to': clean_phone,
            'body': message_text
        }

        with Session(engine) as session:
            queue_item = WhatsAppQueue(
                visit_id=str(visit_id) if visit_id else None,
                payload=json.dumps(payload_dict),
                status="pending"
            )
            session.add(queue_item)
            session.commit()
            
        print("✅ WhatsApp text queued successfully!")
        return {"status": "queued"}

    except Exception as e:
        print(f"WhatsApp text queueing failed: {e}")
        traceback.print_exc()
        return {"status": "error", "message": str(e)}

import asyncio

def _generate_report_pdf_sync(patient, visit, results, lab_info, template_data, barcode_data=None, base_url="http://127.0.0.1:8000/"):
    """
    Optimized Playwright PDF generator — cached assets + fast wait strategy.
    Each call launches its own Playwright context to avoid greenlet threading issues
    when called from FastAPI background tasks.
    """
    print("🚀🚀🚀 PLAYWRIGHT ENGINE IS STARTING (OPTIMIZED)! 🚀🚀🚀")
    try:
        # Use the provided 'results' list directly (which correctly reflects the user's selected tests)

        # Convert all LabInfo images and Template Watermarks to Base64 to bypass network errors completely
        def to_base64(filename):
            if not filename: return filename
            filepath = os.path.join("uploads", filename)
            if os.path.exists(filepath):
                try:
                    with open(filepath, "rb") as img_file:
                        b64 = base64.b64encode(img_file.read()).decode('utf-8')
                        ext = filepath.split('.')[-1].lower()
                        mime = f"image/{ext}" if ext in ['png', 'jpeg', 'jpg', 'gif', 'svg'] else "image/png"
                        return f"data:{mime};base64,{b64}"
                except Exception as e:
                    print(f"⚠️ Failed to encode image {filename}: {e}")
            return filename

        if isinstance(lab_info, dict):
            for key in ['lab_logo', 'lab_stamp_1', 'lab_stamp_2', 'lab_signature_1', 'lab_signature_2', 'lab_image_1', 'lab_image_2', 'lab_qr_1', 'lab_qr_2']:
                if lab_info.get(key):
                    lab_info[key] = to_base64(lab_info[key])
                    
        if template_data and isinstance(template_data, dict):
            elements_data = template_data.get("elements", "[]")
            if isinstance(elements_data, str):
                try:
                    elements_data = json.loads(elements_data)
                except:
                    elements_data = []
            
            # Process watermark images
            elements_list = elements_data.get("elements", []) if isinstance(elements_data, dict) else elements_data
            for el in elements_list:
                if isinstance(el, dict) and el.get("type") == "watermark" and el.get("image"):
                    el["image"] = to_base64(el["image"])
                    
            # MUST put it back as a string so print_report.html `JSON.parse` doesn't crash!
            template_data["elements"] = json.dumps(elements_data)

        # Render Template
        template = templates.get_template("print_report.html")
        html_content = template.render({
            "patient": patient,
            "visit": visit,
            "lab_info": lab_info,
            "template": template_data,
            "barcode_data": barcode_data,
            "results": results 
        })
        
        # Base64 embed the custom Arabic font (cached — no disk I/O after first call)
        alfont_b64 = _get_alfont_b64()
        if alfont_b64:
            html_content = html_content.replace(
                "url('/uploads/alfont_com_FormaDJRArabicDeck-Bold-Testing.otf')",
                f"url('data:font/opentype;base64,{alfont_b64}')"
            )
        
        # Inject Tailwind CSS inline (cached — no disk I/O after first call)
        tailwind_css = _get_tailwind_css()
        if tailwind_css:
            html_content = html_content.replace(
                '<link href="/static/tailwind.min.css" rel="stylesheet">',
                f"<style>{tailwind_css}</style>"
            )
                
        # Inject fonts.css and its fonts directly (cached — no disk I/O after first call)
        fonts_css = _get_fonts_css_with_embedded_fonts()
        if fonts_css:
            html_content = html_content.replace(
                '<link href="/static/vendor/fonts/fonts.css" rel="stylesheet">',
                f"<style>{fonts_css}</style>"
            )
        
        paper_size = template_data.get('paperSize', 'A4').upper()
        os.makedirs("tmp", exist_ok=True)
        html_content = html_content.replace("<head>", f"<head><base href='{base_url}'>")
        
        # ⚡ Launch Playwright fresh in THIS thread's greenlet context (safe for background tasks)
        # Retry once if Chromium crashes (can happen with very large HTML payloads)
        last_error = None
        for attempt in range(2):
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch(
                        headless=True,
                        args=[
                            '--disable-gpu',
                            '--disable-dev-shm-usage',
                            '--disable-setuid-sandbox',
                            '--no-sandbox',
                            '--disable-extensions',
                            '--disable-background-networking',
                            '--disable-sync',
                            '--disable-translate',
                        ]
                    )
                    try:
                        context = browser.new_context(
                            viewport={'width': 794, 'height': 1122},
                            device_scale_factor=1
                        )
                        page = context.new_page()
                        
                        # ⚡ Use 'domcontentloaded' — all assets are already inlined (CSS, fonts, images),
                        # so no network requests need to finish.
                        page.set_content(html_content, wait_until="domcontentloaded", timeout=30000)
                        
                        # CRITICAL: Emulate print media so elements render with @media print CSS rules perfectly
                        page.emulate_media(media="print")
                        page.evaluate("document.fonts.ready")
                        
                        pdf_bytes = page.pdf(
                            format=paper_size,
                            prefer_css_page_size=False,
                            print_background=True,
                            margin={"top": "0", "right": "0", "bottom": "0", "left": "0"}
                        )
                    finally:
                        browser.close()
                    
                with open("tmp/last_whatsapp_report.pdf", "wb") as f: 
                    f.write(pdf_bytes)
                    
                return pdf_bytes
            except Exception as e:
                last_error = e
                if attempt == 0:
                    print(f"⚠️ Playwright attempt 1 failed ({e}), retrying...")
                    continue
                else:
                    raise last_error
        
    except Exception as e:
        traceback.print_exc()
        raise e

async def generate_report_pdf(*args, **kwargs):
    """
    Async wrapper that offloads the entire synchronous Playwright block 
    to a background thread, preventing the FastAPI event loop from freezing.
    """
    return await asyncio.to_thread(_generate_report_pdf_sync, *args, **kwargs)