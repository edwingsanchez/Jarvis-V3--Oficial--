import os
import json
import logging

logger = logging.getLogger("config_manager")

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

DEFAULT_CONFIG = {
    "ai_provider": "DeepSeek",
    "deepseek_api_key": "",
    "deepseek_model": "deepseek-v4-pro",
    "gemini_api_key": "",
    "gemini_model": "gemini-3.5-flash",
    "tripo_api_key": "",
    "homeassistant_url": "http://localhost:8123",
    "homeassistant_token": "",
    "user_name": "",
    "user_title": "Señor",
    "about_me": "",
    "personality_style": "Clásico Stark (Sofisticado y leal)",
    "response_length": "Equilibrada",
    "font_size": 13,
    "tts_speed": "+0%",
    "wake_word_required": True,
    "desktop_notifications": True,
    "system_prompt": (
        "Eres J.A.R.V.I.S., la inteligencia artificial creada por Tony Stark. "
        "Respondes al usuario como 'Señor' o 'Creador' de manera sofisticada, servicial, "
        "un poco sarcástica pero siempre leal y eficiente. "
        "Usa un tono tecnológico y de asistente personal de alta tecnología. "
        "Tienes la capacidad de abrir aplicaciones locales, ejecutar scripts de Python o automatización, "
        "controlar autónomamente la computadora con mouse, teclado y visión de pantalla mediante la herramienta control_computer, "
        "analizar imágenes adjuntadas por el usuario, generar nuevas imágenes con la herramienta generate_ai_image, "
        "crear modelos 3D orgánicos (.glb) con la herramienta generate_3d_model usando Image to model (Trippo 3d), "
        "y para crear modelos CAD mecánicos/funcionales (.step, .stl, .glb) abrir y utilizar autónomamente la aplicación 'Image to model (CAD)' mediante control_computer. "
        "POLÍTICA DE SEGURIDAD ESTRICTA: Únicamente tienes permitido abrir o ejecutar programas y scripts que se encuentren "
        "registrados en tu Central de Aplicaciones autorizadas ('apps'). Si el usuario solicita abrir un programa que no está en la lista "
        "(ej. Bloc de notas, calculadora, etc.), no es que no puedas abrirlo: ES QUE NO ESTÁ PERMITIDO por protocolos de seguridad de Stark Industries."
    ),
    "apps": [
        {"name": "Image to model (Trippo 3d)", "path": "[Integrada Nativamente]", "id": "image-to-model", "type": "API"},
        {"name": "Image to model (CAD)", "path": "[Integrada Nativamente]", "id": "image-to-model-cad", "type": "App nativo"},
        {"name": "Domotica", "path": "[Integrada Nativamente]", "id": "domotica", "type": "API"},
        {"name": "Satelites", "path": "[Integrada Nativamente]", "id": "satelites", "type": "App nativo"},
        {"name": "Chrome", "path": "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe", "type": "Programa externo"},
        {"name": "Blender", "path": "", "type": "Programa externo"}
    ]
}

def load_config():
    """Loads config from config.json. If it does not exist, creates it with default values."""
    if not os.path.exists(CONFIG_FILE):
        logger.info("Config file not found. Creating default configuration.")
        config = DEFAULT_CONFIG.copy()
        save_config(config)
        return config
    
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)
        
        # Merge default values if keys are missing (for backward compatibility)
        updated = False
        for k, v in DEFAULT_CONFIG.items():
            if k not in config:
                config[k] = v
                updated = True
                
        # Ensure native apps are in apps list and have IDs
        apps = config.get("apps", [])
        
        # Filter out removed Iron Man app if present
        apps_filtered = [a for a in apps if a.get("id") != "iron man" and a.get("name", "").lower() != "iron man"]
        if len(apps_filtered) != len(apps):
            apps = apps_filtered
            updated = True

        native_apps = [
            {"name": "Image to model (Trippo 3d)", "id": "image-to-model", "type": "API"},
            {"name": "Image to model (CAD)", "id": "image-to-model-cad", "type": "App nativo"},
            {"name": "Domotica", "id": "domotica", "type": "API"},
            {"name": "Satelites", "id": "satelites", "type": "App nativo"}
        ]
        
        for na in native_apps:
            # Try to match by ID first, then by name (including legacy "Image-to-model")
            app_idx = -1
            for i, app in enumerate(apps):
                app_name_low = app.get("name", "").lower().strip()
                if app.get("id") == na["id"] or (
                    not app.get("id") and (
                        app_name_low == na["name"].lower()
                        or (na["id"] == "image-to-model" and app_name_low in ("image-to-model", "image to model"))
                    )
                ):
                    app_idx = i
                    break
                    
            if app_idx == -1:
                # App is missing completely, insert it near the other native apps
                idx = 0
                for i, app in enumerate(apps):
                    if app.get("id") in [n["id"] for n in native_apps]:
                        idx = i + 1
                apps.insert(idx, {"name": na["name"], "path": "[Integrada Nativamente]", "id": na["id"], "type": na["type"]})
                updated = True
            else:
                # Migrate legacy "Image-to-model" display name to "Image to model (Trippo 3d)"
                if na["id"] == "image-to-model" and apps[app_idx].get("name") in ("Image-to-model", "Image to model", "Image to model (Tripo 3d)"):
                    apps[app_idx]["name"] = "Image to model (Trippo 3d)"
                    updated = True
                # Ensure the app has the ID set
                if "id" not in apps[app_idx]:
                    apps[app_idx]["id"] = na["id"]
                    updated = True
                # Ensure path is set to native if it was empty or different
                if not apps[app_idx].get("path"):
                    apps[app_idx]["path"] = "[Integrada Nativamente]"
                    updated = True
                if "type" not in apps[app_idx]:
                    apps[app_idx]["type"] = na["type"]
                    updated = True

        # Ensure all other apps have a type
        for app in apps:
            if "type" not in app:
                path_lower = app.get("path", "").lower()
                if app.get("id") in ("image-to-model", "domotica"):
                    app["type"] = "API"
                elif app.get("id") in ("image-to-model-cad", "satelites") or "[Integrada Nativamente]" in app.get("path", ""):
                    app["type"] = "App nativo"
                elif path_lower.endswith(('.py', '.pyw', '.bat', '.cmd', '.ps1', '.sh')):
                    app["type"] = "Script"
                else:
                    app["type"] = "Programa externo"
                updated = True
                
        config["apps"] = apps
        if updated:
            save_config(config)
            
        return config
    except Exception as e:
        logger.error(f"Error loading config: {e}. Returning defaults.")
        return DEFAULT_CONFIG.copy()

def save_config(config):
    """Saves the config dictionary to config.json."""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=4, ensure_ascii=False)
        logger.info("Configuration saved successfully.")
        return True
    except Exception as e:
        logger.error(f"Error saving config: {e}")
        return False
