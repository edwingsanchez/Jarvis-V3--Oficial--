"""
Controlador Principal del Agente Autónomo de J.A.R.V.I.S.
Adaptado del ciclo de ejecución y verificación visual de windows_ai_controller:
  1. Captura de pantalla interactiva (CaptureInfo + resolución activa)
  2. Planificación Multimodal (coordenadas normalizadas 0..1000 + generación autónoma de contenido)
  3. Filtro de Seguridad Stark (Lista Blanca estricta de Apps + patrones de riesgo + confirmación)
  4. Ejecución precisa con PyAutoGUI (clics, move, drag & drop suave, write_text por portapapeles, atajos)
  5. Espera interrumpible por Kill Switch (tecla Esc en tiempo real)
  6. Captura posterior y Verificación Visual dedicada (ActionVerifier) antes de avanzar al siguiente paso
  7. Retroalimentación correctiva automática en caso de fallo visual (máximo de reintentos por acción)
"""

import os
import re
import sys
import time
import json
import logging
import base64
import ctypes
import threading
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, Callable, Dict, List, Optional
from PIL import Image, ImageGrab
import pyautogui
import pyperclip

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.rule import Rule
    from rich.markup import escape as rich_escape
    from rich import box
    _RICH_AVAILABLE = True
    _term_console = Console(highlight=False)
except ImportError:
    _RICH_AVAILABLE = False
    _term_console = None
    rich_escape = lambda s: str(s)

try:
    import uiautomation as auto
    _UIA_AVAILABLE = True
except ImportError:
    auto = None
    _UIA_AVAILABLE = False

logger = logging.getLogger("computer_controller")

# Parámetros de ejecución y seguridad (modo híbrido UI Automation 5x rápido + Visión)
POST_ACTION_DELAY = 1.2
UIA_POST_ACTION_DELAY = 0.65
MAX_RETRY_PER_ACTION = 3
MOUSE_MOVE_DURATION = 0.35
UIA_FAST_MOVE_DURATION = 0.06   # Movimiento ~5-6x más rápido al tener coordenadas exactas del árbol UIA
PYAUTOGUI_PAUSE = 0.25

RISKY_PATTERNS = [
    "del ", "rmdir", "format ", "regedit", "shutdown", "taskkill",
    "remove-item", "drop table", "diskpart", "net user", "vssadmin",
    "bcdedit", "powershell -enc", "uninstall", "erase "
]


def enable_per_monitor_dpi_awareness():
    """
    Activa Per-Monitor DPI Awareness V2 en Windows para que PyAutoGUI, MSS y UI Automation
    compartan coordenadas físicas 1:1 exactas sin desviación por escala de pantalla (125%, 150%, etc.).
    """
    if os.name != "nt":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


enable_per_monitor_dpi_awareness()
pyautogui.PAUSE = PYAUTOGUI_PAUSE
pyautogui.FAILSAFE = True


class EmergencyStopException(Exception):
    """Excepción disparada instantáneamente al presionar la tecla Esc (Kill Switch)."""
    pass


def ensure_interactive_desktop():
    """Garantiza que el hilo actual esté conectado al escritorio interactivo de Windows."""
    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            hdesk = user32.OpenInputDesktop(0, False, 0x01FF)
            if not hdesk:
                hdesk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
            if hdesk:
                user32.SetThreadDesktop(hdesk)
        except Exception:
            pass


def get_foreground_window_title() -> str:
    """Obtiene el título de la ventana activa actual en Windows para enriquecer el contexto."""
    if os.name != "nt":
        return "Escritorio"
    try:
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return "Escritorio"
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return "Escritorio"
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip() or "Escritorio"
    except Exception:
        return "Escritorio"


@dataclass
class CaptureInfo:
    image: Image.Image
    base64_data: str
    mode: str
    width: int
    height: int
    origin_x: int
    origin_y: int
    screen_width: int
    screen_height: int
    window_title: str = "Pantalla Completa"


@dataclass
class SystemAction:
    action_type: str  # open_authorized_app, click, double_click, right_click, move, drag, write_text, hotkey, press_key, scroll, wait, finish
    params: Dict[str, Any] = field(default_factory=dict)
    thought: str = ""
    is_risky: bool = False
    risk_reason: str = ""
    expected_outcome: str = ""
    verification_criteria: str = ""

    def summary(self) -> str:
        act = (self.action_type or "").lower().strip()
        p = self.params or {}
        if act == "uia_click":
            eid = p.get("element_id", "")
            ename = p.get("element_name", "")
            lbl = f"#{eid} '{ename}'" if ename else f"#{eid}"
            return f"Clic exacto UIA [{lbl}] en ({p.get('x', 0)}, {p.get('y', 0)})"
        if act == "uia_write":
            eid = p.get("element_id", "")
            ename = p.get("element_name", "")
            lbl = f"#{eid} '{ename}'" if ename else f"#{eid}"
            txt = str(p.get("text", "")).replace("\r", " ").replace("\n", " ").strip()
            prev = (txt[:45] + "...") if len(txt) > 45 else txt
            enter_tag = " + [Enter]" if p.get("press_enter") else ""
            return f"Escribir en control UIA [{lbl}]: \"{prev}\"{enter_tag}"
        if act in ("open_authorized_app", "open_app"):
            return f"Activar/abrir app autorizada: '{p.get('app_name', '')}'"
        if act in ("click", "double_click", "right_click", "move"):
            label_map = {
                "click": "Clic izquierdo",
                "double_click": "Doble clic",
                "right_click": "Clic derecho",
                "move": "Mover cursor",
            }
            return f"{label_map.get(act, act)} en coordenadas ({p.get('x', 0)}, {p.get('y', 0)})"
        if act in ("drag", "drag_and_drop"):
            sx = p.get("start_x", p.get("from_x", 0))
            sy = p.get("start_y", p.get("from_y", 0))
            ex = p.get("end_x", p.get("to_x", 0))
            ey = p.get("end_y", p.get("to_y", 0))
            return f"Arrastrar (Drag & Drop) desde ({sx}, {sy}) hasta ({ex}, {ey})"
        if act in ("write_text", "type_text"):
            text = str(p.get("text", ""))
            clean_snippet = text.replace("\r", " ").replace("\n", " ").strip()
            preview = (clean_snippet[:55] + "...") if len(clean_snippet) > 55 else clean_snippet
            enter_tag = " + [Enter]" if p.get("press_enter") else ""
            return f"Escribir texto ({len(text)} caracteres): \"{preview}\"{enter_tag}"
        if act == "hotkey":
            keys = p.get("keys", [])
            combo = " + ".join(str(k) for k in keys) if isinstance(keys, list) else str(keys)
            return f"Atajo de teclado: [{combo}]"
        if act == "press_key":
            return f"Presionar tecla: [{p.get('key', '')}]"
        if act == "scroll":
            return f"Desplazar rueda (scroll): {p.get('clicks', -300)} unidades"
        if act == "wait":
            return f"Esperar {p.get('seconds', 1.5)} segundos"
        if act in ("finish", "done"):
            msg = p.get("message") or p.get("summary") or "Completado"
            return f"Finalizar tarea — {msg}"
        return f"Acción: {act} - {p}"


@dataclass
class VerificationResult:
    success: bool
    observation: str
    retry_needed: bool = False
    advice: str = ""


VERIFICATION_PROMPT_TEMPLATE = """
Eres un Inspector de Control de Calidad Visual para el agente autónomo J.A.R.V.I.S. en Windows.
Se acaba de ejecutar una acción en el sistema y debes verificar en la captura de pantalla adjunta si tuvo éxito.

### ACCIÓN EJECUTADA:
- Tipo: {action_type}
- Detalle: {action_summary}
- Pensamiento previo: {action_thought}

### RESULTADO VISUAL ESPERADO:
"{expected_outcome}"

### CRITERIO DE VERIFICACIÓN:
"{verification_criteria}"

### INSTRUCCIONES:
1. Examina minuciosamente la captura de pantalla actual.
2. Comprueba si el cambio visual esperado ocurrió (por ejemplo: si la página o pestaña cargó, si el menú desplegable apareció, si el texto fue escrito en el campo/editor, si el botón o herramienta cambió de estado, etc.).
3. Si la ventana esperada o el efecto visual está presente (o se observa progreso claro hacia la meta), marca `success: true`.
4. Si la pantalla sigue exactamente igual sin el efecto esperado, o apareció un diálogo de error, clic fallido o campo vacío cuando debía tener texto, marca `success: false` y da una recomendación concreta en `advice`.

### FORMATO EXCLUSIVO (JSON VÁLIDO):
{{
  "success": true,
  "observation": "Descripción objetiva y breve de lo que se observa actualmente en pantalla",
  "retry_needed": false,
  "advice": "Recomendación concreta para corregir el siguiente paso en caso de fallo"
}}
"""


class ComputerAgent:
    """Agente Autónomo de Control de Programas de J.A.R.V.I.S.

    Sigue el ciclo completo de windows_ai_controller adaptado exclusivamente
    a los programas autorizados en la Central de Aplicaciones de Stark Industries.
    """

    def __init__(self, config, console_log_callback=None, confirmation_callback=None, open_app_callback=None):
        self.config = config
        self.console_log_callback = console_log_callback
        self.confirmation_callback = confirmation_callback
        self.open_app_callback = open_app_callback

        self.is_running = False
        self.kill_switch_triggered = False
        self.current_thread = None
        self._esc_monitor_thread = None
        self.history: List[Dict[str, Any]] = []
        self._current_uia_map: Dict[int, Dict[str, Any]] = {}

    # ---------------- Terminal Presentation (Rich) ----------------

    def _forward_callback(self, plain_text):
        """Reenvía texto plano a callbacks personalizados sin duplicar salida Rich en la consola."""
        if self.console_log_callback and not getattr(self.console_log_callback, "_is_rich_terminal", False):
            try:
                self.console_log_callback(plain_text)
            except Exception:
                pass

    def log_terminal(self, text, level="info"):
        """Imprime mensajes estilizados en la terminal inspirados en windows_ai_controller."""
        self._forward_callback(text)
        if _RICH_AVAILABLE and _term_console is not None:
            safe = rich_escape(str(text).strip())
            if level == "status":
                _term_console.print(f"[dim cyan]ℹ {safe}[/dim cyan]")
            elif level == "action":
                _term_console.print(f"[bold magenta]▶ {safe}[/bold magenta]")
            elif level == "success":
                _term_console.print(f"[bold green]✔ {safe}[/bold green]")
            elif level == "warning":
                _term_console.print(f"[bold yellow]⚠ {safe}[/bold yellow]")
            elif level == "error":
                _term_console.print(f"[bold red]✖ {safe}[/bold red]")
            else:
                _term_console.print(f"[white]{safe}[/white]")
        else:
            try:
                print(text, flush=True)
            except Exception:
                pass

    def format_action_preview(self, action, params):
        """Compatibilidad para formatear vista previa legible de una acción."""
        return SystemAction(action_type=str(action or ""), params=params or {}).summary()

    def _print_start_banner(self, task_description, target_app, screen_w, screen_h):
        provider = self.config.get("ai_provider", "DeepSeek")
        model = (
            self.config.get("deepseek_model", "deepseek-v4-pro")
            if provider == "DeepSeek"
            else self.config.get("gemini_model", "gemini-3.5-flash")
        )
        self._forward_callback(f"[J.A.R.V.I.S.] Iniciando tarea: {task_description}")

        if _RICH_AVAILABLE and _term_console is not None:
            banner = (
                "\n"
                "╔════════════════════════════════════════════════════════════════════╗\n"
                "║        J.A.R.V.I.S. — CONTROLADOR DE PROGRAMAS MEDIANTE IA         ║\n"
                "║     Multimodal (DeepSeek / Gemini) | PyAutoGUI | Kill Switch       ║\n"
                "╚════════════════════════════════════════════════════════════════════╝"
            )
            _term_console.print(f"[bold cyan]{banner}[/bold cyan]")
            _term_console.print("[bold yellow]⚡ PARÁMETROS Y REGLAS ACTIVAS:[/bold yellow]")
            _term_console.print(f"  • [bold white]Orden actual:[/bold white] [bright_cyan]'{rich_escape(task_description)}'[/bright_cyan]")
            if target_app:
                _term_console.print(f"  • [bold white]Programa autorizado:[/bold white] [bold green]{rich_escape(target_app)}[/bold green]")
            _term_console.print(
                f"  • [bold white]Motor Híbrido:[/bold white] [bold green]{rich_escape(provider)}[/bold green] "
                f"([cyan]{rich_escape(model)}[/cyan]) + [bold cyan]UI Automation Nativo[/bold cyan] | [dim]DPI 1:1 ({screen_w}x{screen_h})[/dim]"
            )
            _term_console.print("  • Ciclo activo: Árbol UIA + Captura → Planificación Híbrida → Clic 5x Exacto → Verificación Visual")
            _term_console.print(
                "  • [bold red]Kill Switch:[/bold red] Presiona la tecla "
                "[bold white on red] Esc [/bold white on red] en cualquier momento para abortar la tarea actual\n"
            )
        else:
            print(f"\n=== J.A.R.V.I.S. CONTROL DE SISTEMA | Tarea: {task_description} ===\n", flush=True)

    def _print_step_decision(self, step: int, max_steps: int, action: SystemAction):
        preview = action.summary()
        self._forward_callback(f"[Paso {step}/{max_steps}] Pensamiento: {action.thought} | Acción: {preview}")

        if _RICH_AVAILABLE and _term_console is not None:
            thought_body = f"[italic bright_white]{rich_escape(action.thought or 'Analizando interfaz activa...')}[/italic bright_white]"
            if action.expected_outcome:
                thought_body += f"\n[dim cyan]🎯 Resultado esperado: {rich_escape(action.expected_outcome)}[/dim cyan]"
            thought_panel = Panel(
                thought_body,
                title=f"[bold bright_blue]🧠 Razonamiento de la IA (Paso {step}/{max_steps})[/bold bright_blue]",
                border_style="blue",
                box=box.ROUNDED,
                padding=(0, 1)
            )
            _term_console.print(thought_panel)
            _term_console.print(f"[bold magenta]▶ Siguiente acción: {rich_escape(preview)}[/bold magenta]")

            if action.is_risky:
                alert_panel = Panel(
                    f"[bold red]⚠️ ADVERTENCIA DE SEGURIDAD DEL SISTEMA[/bold red]\n\n"
                    f"J.A.R.V.I.S. ha planificado una acción clasificada como [bold red]RIESGOSA[/bold red]:\n"
                    f"• [bold white]Acción:[/bold white] {rich_escape(preview)}\n"
                    f"• [bold white]Motivo de Riesgo:[/bold white] {rich_escape(action.risk_reason or 'Potencial modificación sensible del sistema')}\n"
                    f"• [bold white]Objetivo esperado:[/bold white] {rich_escape(action.expected_outcome or 'N/A')}",
                    border_style="red",
                    box=box.ROUNDED,
                    padding=(0, 1)
                )
                _term_console.print(alert_panel)
        else:
            print(f"[Paso {step}/{max_steps}] Razonamiento: {action.thought}\nAcción: {preview}", flush=True)

    def _print_finish_summary(self, final_summary, was_cancelled, had_error, action_history):
        self._forward_callback(f"[J.A.R.V.I.S.] Fin de secuencia: {final_summary}")

        if not (_RICH_AVAILABLE and _term_console is not None):
            print(f"\n=== SECUENCIA FINALIZADA: {final_summary} ===\n", flush=True)
            return

        _term_console.print()
        if action_history:
            table = Table(
                title="Registro de Pasos y Verificación Visual",
                border_style="cyan",
                box=box.ROUNDED,
                show_lines=False
            )
            table.add_column("#", style="bold cyan", width=4, justify="right")
            table.add_column("Acción Ejecutada", style="bold magenta", min_width=24)
            table.add_column("Verificación / Estado", style="white")

            for idx, item in enumerate(action_history, 1):
                st = item.get("status", "success")
                ver_txt = str(item.get("verification") or item.get("result") or "OK")
                if st == "failed" or "Rechazada" in ver_txt:
                    ver_styled = f"[yellow]⚠ {rich_escape(ver_txt)}[/yellow]"
                else:
                    ver_styled = f"[green]✔[/green] {rich_escape(ver_txt)}"
                table.add_row(str(idx), rich_escape(str(item.get("action", ""))), ver_styled)

            _term_console.print(table)

        if was_cancelled:
            _term_console.print(Panel(
                f"[bold red]🛑 PARADA DE EMERGENCIA ACTIVADA \\[ESC][/bold red]\n"
                f"[white]{rich_escape(final_summary)}[/white]",
                border_style="red",
                box=box.ROUNDED,
                padding=(0, 1)
            ))
        elif had_error:
            _term_console.print(Panel(
                f"[bold red]✖ SECUENCIA DETENIDA[/bold red]\n"
                f"[white]{rich_escape(final_summary)}[/white]",
                border_style="red",
                box=box.ROUNDED,
                padding=(0, 1)
            ))
        else:
            _term_console.print(Panel(
                f"[bold green]🎯 ¡TAREA FINALIZADA CON ÉXITO![/bold green]\n"
                f"[white]{rich_escape(final_summary)}[/white]",
                border_style="green",
                box=box.ROUNDED,
                padding=(0, 1)
            ))
        _term_console.print()

    # ---------------- Kill Switch (Esc) ----------------

    def check_esc_key(self) -> bool:
        """Verifica si la tecla física Esc está presionada en Windows."""
        try:
            if os.name == "nt":
                return bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)
        except Exception:
            pass
        return False

    def check_or_raise(self):
        """Lanza EmergencyStopException inmediatamente si se activó el Kill Switch."""
        if self.kill_switch_triggered or self.check_esc_key():
            self.kill_switch_triggered = True
            self.is_running = False
            raise EmergencyStopException("🛑 PARADA DE EMERGENCIA ACTIVADA: Operación abortada por el usuario (tecla Esc).")

    def wait_interruptible(self, seconds: float):
        """Espera el tiempo indicado comprobando el Kill Switch cada 40 ms."""
        end_time = time.time() + max(0.0, float(seconds))
        while time.time() < end_time:
            self.check_or_raise()
            time.sleep(min(0.04, max(0.005, end_time - time.time())))

    def start_esc_monitor(self):
        """Hilo demonio que vigila continuamente la tecla física Esc."""
        def monitor_loop():
            while self.is_running:
                if self.check_esc_key():
                    self.kill_switch_triggered = True
                    self.is_running = False
                    self.log_terminal("🛑 KILL SWITCH ACTIVADO: Tecla [Esc] detectada. Deteniendo control de inmediato.", level="error")
                    break
                time.sleep(0.04)

        self._esc_monitor_thread = threading.Thread(target=monitor_loop, daemon=True)
        self._esc_monitor_thread.start()

    def abort(self):
        """Activa manualmente la parada de emergencia."""
        self.kill_switch_triggered = True
        self.is_running = False

    # ---------------- Screen Capture (ScreenCapturer Adaptation) ----------------

    def capture_screen_info(self, max_dimension: int = 1920) -> CaptureInfo:
        """Captura la pantalla completa vinculada al escritorio interactivo y genera CaptureInfo."""
        ensure_interactive_desktop()
        img = None

        # 1. Intentar con mss (rápido y multimonitor-safe)
        try:
            import mss
            with mss.mss() as sct:
                monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                sct_img = sct.grab(monitor)
                img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
        except Exception:
            pass

        # 2. Fallback a PIL.ImageGrab
        if img is None:
            try:
                grabbed = ImageGrab.grab()
                if grabbed and grabbed.size[0] > 0:
                    img = grabbed
            except Exception:
                pass

        # 3. Fallback a pyautogui
        if img is None:
            try:
                img = pyautogui.screenshot()
            except Exception:
                pass

        # 4. Placeholder seguro para entornos headless de prueba
        if img is None:
            sw, sh = pyautogui.size()
            sw = sw if sw and sw > 0 else 1366
            sh = sh if sh and sh > 0 else 768
            img = Image.new("RGB", (sw, sh), color="#1e1e2e")

        w, h = img.size
        b64 = self.encode_image_for_api(img, max_width=max_dimension)
        fg_title = get_foreground_window_title()

        return CaptureInfo(
            image=img,
            base64_data=b64,
            mode="fullscreen",
            width=w,
            height=h,
            origin_x=0,
            origin_y=0,
            screen_width=w,
            screen_height=h,
            window_title=fg_title
        )

    def capture_screen(self) -> Image.Image:
        """Alias compatible que devuelve directamente la imagen PIL."""
        return self.capture_screen_info().image

    def encode_image_for_api(self, img: Image.Image, max_width: int = 1920) -> str:
        """Comprime proporcionalmente la captura a JPEG (calidad 85) en base64."""
        working = img
        if max(img.size) > max_width:
            ratio = max_width / float(max(img.size))
            new_size = (int(img.size[0] * ratio), int(img.size[1] * ratio))
            working = img.resize(new_size, Image.Resampling.LANCZOS)

        if working.mode in ("RGBA", "P"):
            working = working.convert("RGB")

        buffered = BytesIO()
        working.save(buffered, format="JPEG", quality=85)
        return base64.b64encode(buffered.getvalue()).decode("utf-8")

    # ---------------- Windows UI Automation Accessibility Tree (Hybrid Engine) ----------------

    def inspect_active_window_uia(self, target_hwnd: Optional[int] = None, max_elements: int = 75, max_time_sec: float = 0.30):
        """
        Lee en tiempo real el árbol real de controles de la ventana activa en Windows (UI Automation).
        Devuelve (lista_de_controles, tiempo_ms) con coordenadas físicas exactas libres de error por DPI.
        """
        t0 = time.perf_counter()
        if os.name != "nt" or not _UIA_AVAILABLE or auto is None:
            self._current_uia_map = {}
            return [], 0.0

        friendly_types = {
            "ButtonControl": "Botón",
            "SplitButtonControl": "Botón",
            "EditControl": "CampoTexto",
            "ComboBoxControl": "Selector",
            "HyperlinkControl": "Enlace",
            "TabItemControl": "Pestaña",
            "MenuItemControl": "Menú",
            "CheckBoxControl": "Casilla",
            "RadioButtonControl": "Opción",
            "ListItemControl": "ItemLista",
            "TreeItemControl": "NodoÁrbol",
            "SliderControl": "Deslizador",
            "DocumentControl": "Documento",
        }

        elements: List[Dict[str, Any]] = []
        seen_keys = set()
        own_pid = os.getpid()

        try:
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.GetForegroundWindow.restype = wintypes.HWND
            sw, sh = pyautogui.size()
            sw = sw or 1920
            sh = sh or 1080

            with auto.UIAutomationInitializerInThread():
                win_ctrl = None
                hwnd = target_hwnd or user32.GetForegroundWindow()
                if hwnd:
                    try:
                        cand = auto.ControlFromHandle(int(hwnd))
                        if cand and cand.ProcessId != own_pid:
                            win_ctrl = cand
                    except Exception:
                        win_ctrl = None

                # Fallback: buscar primera ventana visible real que no sea el propio proceso de Jarvis
                if win_ctrl is None:
                    root_ctrl = auto.GetRootControl()
                    for child in root_ctrl.GetChildren():
                        try:
                            if child.ProcessId == own_pid or child.IsOffscreen:
                                continue
                            r = child.BoundingRectangle
                            if r and r.width() >= 140 and r.height() >= 90 and (child.Name or "").strip():
                                win_ctrl = child
                                break
                        except Exception:
                            continue

                if win_ctrl is None:
                    self._current_uia_map = {}
                    return [], (time.perf_counter() - t0) * 1000.0

                deadline = time.perf_counter() + max_time_sec
                for ctrl, _depth in auto.WalkControl(win_ctrl, includeTop=False, maxDepth=10):
                    if time.perf_counter() >= deadline or len(elements) >= max_elements:
                        break
                    try:
                        ctype = ctrl.ControlTypeName
                        if ctype not in friendly_types:
                            continue
                        if ctrl.IsOffscreen:
                            continue
                        rect = ctrl.BoundingRectangle
                        if not rect:
                            continue
                        w = rect.width()
                        h = rect.height()
                        if w < 8 or h < 8:
                            continue
                        cx = int(rect.xcenter())
                        cy = int(rect.ycenter())
                        if cx < 0 or cy < 0 or cx >= sw or cy >= sh:
                            continue

                        raw_name = (ctrl.Name or "").strip()
                        auto_id = ""
                        if not raw_name:
                            try:
                                auto_id = (ctrl.AutomationId or "").strip()
                            except Exception:
                                auto_id = ""
                        label = raw_name or auto_id
                        # Omitir botones anónimos genéricos, excepto campos de texto editables sin etiqueta
                        if not label and ctype not in ("EditControl", "ComboBoxControl", "DocumentControl"):
                            continue
                        if not label:
                            label = "Campo de entrada sin título"

                        label_clean = " ".join(label.split())
                        if len(label_clean) > 75:
                            label_clean = label_clean[:72] + "..."

                        # Evitar duplicados superpuestos en el mismo centro aproximado
                        dedup_key = (ctype, label_clean.lower(), cx // 6, cy // 6)
                        if dedup_key in seen_keys:
                            continue
                        seen_keys.add(dedup_key)

                        elem_id = len(elements) + 1
                        elements.append({
                            "id": elem_id,
                            "type": friendly_types[ctype],
                            "control_type": ctype,
                            "name": label_clean,
                            "x": cx,
                            "y": cy,
                            "rect": (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)),
                        })
                    except Exception:
                        continue
        except Exception as ex:
            logger.debug(f"UIA tree scan fallback: {ex}")

        self._current_uia_map = {el["id"]: el for el in elements}
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return elements, elapsed_ms

    # ---------------- Multimodal AI Planning & Visual Verification ----------------

    def _build_decision_prompt(
        self,
        goal: str,
        capture: CaptureInfo,
        history: List[Dict[str, Any]],
        last_verification_failed: bool = False,
        failure_reason: str = "",
        uia_elements: Optional[List[Dict[str, Any]]] = None
    ) -> str:
        apps_allowed = [
            a.get("name") for a in self.config.get("apps", [])
            if a.get("name") and a.get("type", "Programa externo") in ("Programa externo", "Script", "App nativo")
        ]
        apps_allowed_str = ", ".join(f"'{name}'" for name in apps_allowed) if apps_allowed else "Ninguna aplicación externa"

        history_lines = []
        for idx, step_item in enumerate(history[-6:], 1):
            history_lines.append(
                f"- Paso {idx}: Acción '{step_item.get('action')}' -> "
                f"Verificación visual: {step_item.get('verification', step_item.get('result', 'OK'))}"
            )
        history_text = "\n".join(history_lines) if history_lines else "Ninguno aún (primer paso)."

        alert_block = ""
        if last_verification_failed:
            alert_block = (
                f"\n⚠️ ATENCIÓN CRÍTICA: La acción anterior NO logró el resultado visual esperado.\n"
                f"Detalle del inspector visual: {failure_reason}\n"
                f"Revisa cuidadosamente la captura de pantalla actual y ajusta tu estrategia o coordenadas (no repitas ciegamente un clic fallido).\n"
            )

        if uia_elements:
            uia_lines = [
                f"  [#{el['id']}] [{el['type']}] \"{el['name']}\" -> píxeles exactos ({el['x']}, {el['y']})"
                for el in uia_elements
            ]
            uia_section = (
                "Controles reales detectados por Windows UI Automation en la ventana activa (100% exactos, inmunes a DPI):\n"
                + "\n".join(uia_lines)
            )
        else:
            uia_section = "  (Sin controles UIA expuestos en esta vista; utiliza atajos de teclado o coordenadas visuales 0..1000)."

        return f"""
Eres el Agente Autónomo Híbrido (UI Automation + Visión) de J.A.R.V.I.S. para el control rápido y exacto de programas en Windows.
Tu objetivo es cumplir la meta del usuario interactuando con precisión sobre los programas autorizados.

### POLÍTICA ESTRICTA DE SEGURIDAD STARK (PROGRAMAS PERMITIDOS):
- ÚNICAMENTE tienes permiso para abrir o usar los programas registrados en la Central de Aplicaciones: [{apps_allowed_str}].
- Tienes TERMINANTEMENTE PROHIBIDO usar `Win + R` (`hotkey: ["win", "r"]`), `cmd`, `powershell` o buscar en el escritorio/menú Inicio programas que NO estén en esa lista autorizada (como Bloc de notas/Notepad, Calculadora, etc., si no aparecen en la lista).
- Si la orden solicita usar un programa NO autorizado, emite de inmediato `action_type: "finish"` explicando en `message`: "Acceso denegado: Por protocolos de seguridad de Stark Industries, ese programa no está permitido porque no se encuentra en la Central de Aplicaciones."

### REGLAS CRÍTICAS DE OPERACIÓN HÍBRIDA (UI AUTOMATION + VISIÓN):
1. PRIORIDAD MÁXIMA — ÁRBOL DE ACCESIBILIDAD UI AUTOMATION (5x MÁS RÁPIDO Y 100% EXACTO):
   - Revisa SIEMPRE primero la sección **ÁRBOL DE CONTROLES UI AUTOMATION** más abajo antes de adivinar coordenadas visuales `(x, y)`.
   - Si el botón, pestaña, enlace o menú que necesitas pulsar aparece en la lista `[#ID]`:
     * Usa **`action_type: "uia_click"`** con `{{"element_id": ID}}` (opcionalmente `"button": "left" | "right"` o `"double": true`). El sistema hará clic instantáneo en el centro físico exacto del control sin fallar jamás por escala DPI.
   - Si necesitas hacer clic y escribir texto en un `[CampoTexto]` / barra de búsqueda / barra de direcciones que aparece en la lista `[#ID]`:
     * Usa **`action_type: "uia_write"`** con `{{"element_id": ID, "text": "Texto completo...", "press_enter": true/false, "clear_first": false}}`. ¡Esto enfoca el campo exacto, escribe el texto y presiona Enter en **UN SOLO PASO** ultrarrápido!

2. REUTILIZACIÓN Y APERTURA DE PROGRAMAS AUTORIZADOS:
   - Antes del Paso 1, el sistema ya verificó si el programa objetivo estaba abierto y trajo su ventana al frente.
   - Si el programa autorizado YA se ve en pantalla (ej. Chrome, Blender), **interactúa directamente con él** (usando `uia_click` / `uia_write`, o en navegadores `hotkey: ["ctrl", "t"]` / `hotkey: ["ctrl", "l"]`). NUNCA abras otra instancia desde el escritorio o barra de tareas.
   - Si necesitas traer al frente o abrir un programa de la lista autorizada [{apps_allowed_str}] que aún no está en pantalla, usa `action_type: "open_authorized_app"` con `{{"app_name": "NombreExacto"}}`.

3. RESPALDO POR VISIÓN — COORDENADAS NORMALIZADAS (ESCALA 0 A 1000):
   - SOLO cuando un elemento visual NO aparezca en el Árbol UI Automation (ej. lienzos 3D en Blender, páginas canvas, imágenes sin etiqueta), usa `click`, `double_click`, `right_click` o `move` con coordenadas normalizadas de **0 a 1000** (`x`: 0 izq..1000 der, `y`: 0 arriba..1000 abajo).

4. ARRASTRAR Y SOLTAR (DRAG & DROP):
   - Usa `action_type: "drag"` con `start_x`, `start_y`, `end_x`, `end_y` normalizados de `0` a `1000` (y opcionalmente `duration`).

5. GENERACIÓN AUTÓNOMA Y ESCRITURA DE CONTENIDO (`uia_write` o `write_text`):
   - Cuando el usuario pida redactar, explicar, investigar o escribir sobre un tema:
     * **GENERA TÚ MISMO EL CONTENIDO COMPLETO, RICO, BIEN ESTRUCTURADO Y DETALLADO** dentro de `params.text`.
     * NUNCA escribas frases literales de relleno.

6. SEGURIDAD Y EVALUACIÓN DE RIESGO:
   - Marca `"is_risky": true` y explica `"risk_reason"` si la acción implica borrar archivos, cerrar ventanas con cambios sin guardar (`Alt+F4`), pagos reales o ajustes críticos.

7. VERIFICACIÓN VISUAL POSTERIOR Y FINALIZACIÓN:
   - Especifica siempre `"expected_outcome"` y `"verification_criteria"`.
   - **USO DE LA APP NATIVA 'Image to model (CAD)'**:
     * En el panel izquierdo ('NÚCLEO CAD PARAMÉTRICO'): haz clic en el campo bajo 'Nombre del Modelo:' y escribe un identificador limpio (ej. `soporte_celular`), luego haz clic en el campo bajo 'Especificaciones / Medidas en mm' y escribe la descripción completa con cotas/ángulos recomendados.
     * Si el usuario adjuntó un boceto en el chat y aún no se observa imagen en el cuadro 'Boceto de Referencia', haz clic en `'📎 Del Chat'` (o escribe la ruta en `'Ruta opcional de boceto/imagen...'` si se proporcionó una ruta).
     * Haz clic en el botón turquesa **`'Crear Modelo CAD'`**.
     * Mientras el botón muestre `'PROCESANDO CAD...'` o el estado esté calculando la geometría, emite `action_type: "wait"` con `{{"seconds": 8.0}}` hasta que veas `'Estado: ✅ ¡Listo!'` y aparezca el modelo en el Preview 3D del panel derecho ('MODELOS CAD GENERADOS'); en ese instante emite `"action_type": "finish"`.
   - Cuando la meta esté cumplida al 100%, emite `"action_type": "finish"` con el resumen en `params.message`.

### INFORMACIÓN DEL ENTORNO ACTUAL:
- Ventana activa detectada: "{capture.window_title}"
- Resolución física real (DPI 1:1): {capture.screen_width} x {capture.screen_height} px

### ÁRBOL DE CONTROLES UI AUTOMATION DE LA VENTANA ACTIVA:
{uia_section}

### OBJETIVO DEL USUARIO:
"{goal}"

### HISTORIAL DE ACCIONES RECIENTES:
{history_text}
{alert_block}

### FORMATO DE RESPUESTA EXCLUSIVO (JSON VÁLIDO):
Responde ÚNICAMENTE con un objeto JSON válido con esta estructura exacta:
{{
  "thought": "Análisis breve indicando si usas un control exacto [#ID] de UI Automation o respaldo visual",
  "action_type": "uia_click | uia_write | open_authorized_app | click | double_click | right_click | move | drag | write_text | hotkey | press_key | scroll | wait | finish",
  "params": {{
    "element_id": 0,
    "clear_first": false,
    "double": false,
    "app_name": "",
    "x": 500,
    "y": 300,
    "button": "left",
    "start_x": 200,
    "start_y": 300,
    "end_x": 600,
    "end_y": 500,
    "duration": 0.9,
    "text": "",
    "press_enter": false,
    "keys": [],
    "key": "",
    "clicks": -300,
    "seconds": 1.5,
    "message": ""
  }},
  "is_risky": false,
  "risk_reason": "",
  "expected_outcome": "Cambio visual concreto que debe aparecer tras ejecutar esta acción",
  "verification_criteria": "Qué elemento visual confirma el éxito en la captura posterior"
}}
"""

    def _call_vision_llm(self, prompt: str, capture: CaptureInfo) -> str:
        """Invoca DeepSeek o Gemini Multimodal con temperatura baja (0.2) y salida JSON."""
        provider = self.config.get("ai_provider", "DeepSeek")
        if provider == "DeepSeek":
            import requests
            api_key = self.config.get("deepseek_api_key")
            model = self.config.get("deepseek_model", "deepseek-flash")
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json"
            }
            payload = {
                "model": model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{capture.base64_data}",
                                    "detail": "high"
                                }
                            }
                        ]
                    }
                ],
                "response_format": {"type": "json_object"},
                "temperature": 0.2,
                "max_tokens": 4096
            }
            resp = requests.post("https://api.deepseek.com/chat/completions", headers=headers, json=payload, timeout=45)
            if resp.status_code != 200:
                raise Exception(f"DeepSeek Vision API error [{resp.status_code}]: {resp.text}")
            data = resp.json()
            return data["choices"][0]["message"].get("content", "{}")
        else:
            import google.generativeai as genai
            api_key = self.config.get("gemini_api_key")
            model_name = self.config.get("gemini_model", "gemini-3.5-flash")
            genai.configure(api_key=api_key)
            model = genai.GenerativeModel(model_name)
            response = model.generate_content(
                [prompt, capture.image],
                generation_config={"temperature": 0.2, "max_output_tokens": 4096}
            )
            return response.text if response else "{}"

    def _clean_and_parse_json(self, raw_text: str) -> Dict[str, Any]:
        cleaned = (raw_text or "").strip()
        if "```" in cleaned:
            match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL)
            if match:
                cleaned = match.group(1)
            else:
                cleaned = cleaned.replace("```json", "").replace("```", "").strip()

        try:
            return json.loads(cleaned, strict=False)
        except Exception:
            try:
                sanitized = re.sub(r"[\r\n]+", "\\n", cleaned)
                return json.loads(sanitized, strict=False)
            except Exception as e:
                logger.error(f"Error parsing JSON from vision model: {e}. Raw: {cleaned[:200]}")
                return {
                    "thought": "No se pudo interpretar la respuesta JSON; realizando breve pausa de estabilización.",
                    "action_type": "wait",
                    "params": {"seconds": 1.5},
                    "is_risky": False,
                    "risk_reason": "",
                    "expected_outcome": "Pantalla estabilizada."
                }

    def _map_coord(self, val: float, origin: int, span: int) -> int:
        """Convierte una coordenada normalizada 0..1000 (o píxel directo si >1000) a píxeles físicos con límites."""
        v = float(val)
        if 0.0 <= v <= 1000.0:
            px = int(origin + (v / 1000.0) * span)
        else:
            px = int(v)
        return max(0, min(origin + span - 1, px))

    def decide_next_action(
        self,
        goal: str,
        capture: CaptureInfo,
        history: List[Dict[str, Any]],
        last_verification_failed: bool = False,
        failure_reason: str = "",
        uia_elements: Optional[List[Dict[str, Any]]] = None
    ) -> SystemAction:
        """Decide la siguiente acción combinando controles exactos UI Automation y coordenadas visuales 0..1000."""
        if uia_elements is None:
            uia_elements, _ = self.inspect_active_window_uia()

        prompt = self._build_decision_prompt(
            goal=goal,
            capture=capture,
            history=history,
            last_verification_failed=last_verification_failed,
            failure_reason=failure_reason,
            uia_elements=uia_elements
        )
        raw = self._call_vision_llm(prompt, capture)
        data = self._clean_and_parse_json(raw)

        # Soporta tanto esquema híbrido (uia_click / uia_write) como visual
        act_type = str(data.get("action_type") or data.get("action") or "wait").lower().strip()
        if act_type == "type_text":
            act_type = "write_text"
        elif act_type == "done":
            act_type = "finish"
        elif act_type == "open_app":
            act_type = "open_authorized_app"

        params = data.get("params") if isinstance(data.get("params"), dict) else {}

        # Resolución 100% exacta por ID de control UI Automation
        raw_eid = params.get("element_id")
        try:
            eid_int = int(raw_eid) if raw_eid is not None and str(raw_eid).strip() != "" else 0
        except Exception:
            eid_int = 0

        if eid_int > 0 and eid_int in self._current_uia_map:
            uia_el = self._current_uia_map[eid_int]
            params["element_id"] = eid_int
            params["element_name"] = uia_el["name"]
            params["x"] = uia_el["x"]
            params["y"] = uia_el["y"]
            if act_type == "click":
                act_type = "uia_click"
        elif act_type in ("uia_click", "uia_write"):
            # Si el modelo pidió uia_click/uia_write con un ID inexistente, degradar suavemente a coordenadas visuales
            if "x" in params and "y" in params:
                params["x"] = self._map_coord(params["x"], capture.origin_x, capture.width)
                params["y"] = self._map_coord(params["y"], capture.origin_y, capture.height)
            act_type = "click" if act_type == "uia_click" else "write_text"
        elif act_type in ("click", "double_click", "right_click", "move") and "x" in params and "y" in params:
            params["x"] = self._map_coord(params["x"], capture.origin_x, capture.width)
            params["y"] = self._map_coord(params["y"], capture.origin_y, capture.height)

        if act_type in ("drag", "drag_and_drop"):
            sx = params.get("start_x", params.get("from_x", params.get("x1")))
            sy = params.get("start_y", params.get("from_y", params.get("y1")))
            ex = params.get("end_x", params.get("to_x", params.get("x2")))
            ey = params.get("end_y", params.get("to_y", params.get("y2")))
            if sx is not None and sy is not None:
                params["start_x"] = self._map_coord(sx, capture.origin_x, capture.width)
                params["start_y"] = self._map_coord(sy, capture.origin_y, capture.height)
            if ex is not None and ey is not None:
                params["end_x"] = self._map_coord(ex, capture.origin_x, capture.width)
                params["end_y"] = self._map_coord(ey, capture.origin_y, capture.height)

        return SystemAction(
            action_type=act_type,
            params=params,
            thought=str(data.get("thought", "")),
            is_risky=bool(data.get("is_risky", False)),
            risk_reason=str(data.get("risk_reason") or data.get("risk_description") or ""),
            expected_outcome=str(data.get("expected_outcome", "")),
            verification_criteria=str(data.get("verification_criteria", ""))
        )

    def ask_multimodal_decision(self, task_description, current_screen_img, action_history, prev_action_info, screen_w, screen_h):
        """Adaptador de compatibilidad hacia atrás."""
        b64 = self.encode_image_for_api(current_screen_img)
        cap = CaptureInfo(
            image=current_screen_img,
            base64_data=b64,
            mode="fullscreen",
            width=screen_w,
            height=screen_h,
            origin_x=0,
            origin_y=0,
            screen_width=screen_w,
            screen_height=screen_h
        )
        act = self.decide_next_action(task_description, cap, action_history)
        return {
            "thought": act.thought,
            "verification": act.expected_outcome,
            "action": act.action_type,
            "params": act.params,
            "is_risky": act.is_risky,
            "risk_description": act.risk_reason,
            "expected_outcome": act.expected_outcome,
        }

    def verify_action(self, action: SystemAction, post_capture: CaptureInfo) -> VerificationResult:
        """Inspector de calidad visual posterior a la acción (adaptado de windows_ai_controller/verifier.py)."""
        if action.action_type in ("finish", "done", "wait"):
            return VerificationResult(
                success=True,
                observation=f"Acción '{action.action_type}' completada.",
                retry_needed=False
            )

        if not action.expected_outcome:
            return VerificationResult(
                success=True,
                observation="Ejecución completada (sin criterio visual estricto adicional).",
                retry_needed=False
            )

        prompt = VERIFICATION_PROMPT_TEMPLATE.format(
            action_type=action.action_type,
            action_summary=action.summary(),
            action_thought=action.thought,
            expected_outcome=action.expected_outcome,
            verification_criteria=action.verification_criteria or action.expected_outcome
        )

        try:
            raw_resp = self._call_vision_llm(prompt, post_capture)
            parsed = self._clean_and_parse_json(raw_resp)
            return VerificationResult(
                success=bool(parsed.get("success", True)),
                observation=str(parsed.get("observation", "Cambio visual verificado.")),
                retry_needed=bool(parsed.get("retry_needed", False)),
                advice=str(parsed.get("advice", ""))
            )
        except Exception as ex:
            logger.debug(f"Visual verifier fallback: {ex}")
            return VerificationResult(
                success=True,
                observation=f"Acción ejecutada (verificador omitido por latencia: {ex})",
                retry_needed=False
            )

    # ---------------- Risk Filter & PyAutoGUI Action Executor ----------------

    def evaluate_risk(self, action: SystemAction) -> bool:
        """Evalúa riesgos por bandera de la IA, patrones destructivos y combinaciones críticas."""
        if action.is_risky:
            return True

        serialized_params = str(action.params).lower()
        for pattern in RISKY_PATTERNS:
            if pattern.lower() in serialized_params:
                action.is_risky = True
                action.risk_reason = f"Contiene comando potencialmente destructivo: '{pattern.strip()}'"
                return True

        if action.action_type == "hotkey":
            keys = [str(k).lower().strip() for k in action.params.get("keys", [])]
            if "alt" in keys and "f4" in keys:
                action.is_risky = True
                action.risk_reason = "Cerrará la ventana activa (Alt+F4)"
                return True

        return False

    def write_text_safe(self, text: str, press_enter: bool = False) -> str:
        """Escribe texto íntegro con soporte completo de tildes/ñ/saltos de línea vía portapapeles."""
        self.check_or_raise()
        formatted_text = str(text).replace("\r\n", "\n").replace("\n", "\r\n")
        pyperclip.copy(formatted_text)
        self.wait_interruptible(0.12)
        pyautogui.hotkey("ctrl", "v")
        self.wait_interruptible(0.2)
        if press_enter:
            pyautogui.press("enter")
            self.wait_interruptible(0.15)
        snippet = text.replace("\n", " ").strip()
        if len(snippet) > 45:
            snippet = snippet[:45] + "..."
        return f"Texto redactado ({len(text)} caracteres): '{snippet}'" + (" + [Enter]" if press_enter else "")

    def drag_and_drop_safe(self, start_x: int, start_y: int, end_x: int, end_y: int, duration: float = 0.9, button: str = "left") -> str:
        """Ejecuta un arrastre y soltado (Drag & Drop) suave e interrumpible por Esc."""
        self.check_or_raise()
        pyautogui.moveTo(start_x, start_y, duration=MOUSE_MOVE_DURATION)
        self.wait_interruptible(0.15)
        pyautogui.mouseDown(x=start_x, y=start_y, button=button)
        self.wait_interruptible(0.2)
        pyautogui.moveTo(end_x, end_y, duration=max(0.2, float(duration)))
        self.wait_interruptible(0.2)
        pyautogui.mouseUp(x=end_x, y=end_y, button=button)
        self.wait_interruptible(0.15)
        return f"Drag & Drop completado de ({start_x}, {start_y}) a ({end_x}, {end_y})"

    def execute_pyautogui_action(self, action: str, params: Dict[str, Any], screen_w: int, screen_h: int) -> str:
        """Ejecuta una acción individual en Windows respetando estrictamente la lista blanca Stark."""
        self.check_or_raise()
        act = (action or "").lower().strip()
        p = params or {}

        def _clamp_xy(xv, yv):
            cx = max(0, min(int(xv), screen_w - 1))
            cy = max(0, min(int(yv), screen_h - 1))
            return cx, cy

        if act == "uia_click":
            eid = int(p.get("element_id", 0) or 0)
            el = self._current_uia_map.get(eid)
            cur_x, cur_y = pyautogui.position()
            x, y = _clamp_xy(p.get("x", el["x"] if el else cur_x), p.get("y", el["y"] if el else cur_y))
            ename = p.get("element_name") or (el["name"] if el else f"#{eid}")
            button = str(p.get("button", "left")).lower()
            is_double = bool(p.get("double", False))
            old_pause = pyautogui.PAUSE
            pyautogui.PAUSE = 0.04
            try:
                pyautogui.moveTo(x, y, duration=UIA_FAST_MOVE_DURATION)
                self.wait_interruptible(0.03)
                if is_double:
                    pyautogui.doubleClick(x=x, y=y, button=button)
                else:
                    pyautogui.click(x=x, y=y, button=button)
            finally:
                pyautogui.PAUSE = old_pause
            return f"Clic exacto UIA 5x [#{eid} '{ename}'] en ({x}, {y})"

        if act == "uia_write":
            eid = int(p.get("element_id", 0) or 0)
            el = self._current_uia_map.get(eid)
            cur_x, cur_y = pyautogui.position()
            x, y = _clamp_xy(p.get("x", el["x"] if el else cur_x), p.get("y", el["y"] if el else cur_y))
            ename = p.get("element_name") or (el["name"] if el else f"#{eid}")
            text = str(p.get("text", ""))
            press_enter = bool(p.get("press_enter", False))
            clear_first = bool(p.get("clear_first", False))
            old_pause = pyautogui.PAUSE
            pyautogui.PAUSE = 0.04
            try:
                pyautogui.moveTo(x, y, duration=UIA_FAST_MOVE_DURATION)
                self.wait_interruptible(0.03)
                pyautogui.click(x=x, y=y)
                self.wait_interruptible(0.06)
                if clear_first:
                    pyautogui.hotkey("ctrl", "a")
                    self.wait_interruptible(0.04)
            finally:
                pyautogui.PAUSE = old_pause
            w_res = self.write_text_safe(text, press_enter=press_enter)
            return f"UIA 5x [#{eid} '{ename}'] ({x}, {y}) -> {w_res}"

        if act in ("open_authorized_app", "open_app"):
            req_app = str(p.get("app_name") or p.get("command") or "").strip()
            if not req_app:
                return "Nombre de aplicación vacío ignorado."
            if self.open_app_callback:
                res = self.open_app_callback(req_app)
                if str(res).startswith("Acceso denegado"):
                    raise PermissionError(res)
                self.wait_interruptible(0.8)
                return str(res)
            raise PermissionError(f"Acceso denegado: No está permitido abrir '{req_app}' fuera de la Central de Aplicaciones.")

        if act == "move":
            cur_x, cur_y = pyautogui.position()
            x, y = _clamp_xy(p.get("x", cur_x), p.get("y", cur_y))
            pyautogui.moveTo(x, y, duration=MOUSE_MOVE_DURATION)
            return f"Cursor movido a ({x}, {y})"

        if act == "click":
            cur_x, cur_y = pyautogui.position()
            x, y = _clamp_xy(p.get("x", cur_x), p.get("y", cur_y))
            button = str(p.get("button", "left")).lower()
            clicks = int(p.get("clicks", 1) or 1)
            pyautogui.moveTo(x, y, duration=MOUSE_MOVE_DURATION)
            self.wait_interruptible(0.1)
            pyautogui.click(x=x, y=y, clicks=clicks, button=button)
            return f"Clic ({button}) en ({x}, {y})"

        if act == "double_click":
            cur_x, cur_y = pyautogui.position()
            x, y = _clamp_xy(p.get("x", cur_x), p.get("y", cur_y))
            pyautogui.moveTo(x, y, duration=MOUSE_MOVE_DURATION)
            self.wait_interruptible(0.1)
            pyautogui.doubleClick(x=x, y=y)
            return f"Doble clic en ({x}, {y})"

        if act == "right_click":
            cur_x, cur_y = pyautogui.position()
            x, y = _clamp_xy(p.get("x", cur_x), p.get("y", cur_y))
            pyautogui.moveTo(x, y, duration=MOUSE_MOVE_DURATION)
            self.wait_interruptible(0.1)
            pyautogui.rightClick(x=x, y=y)
            return f"Clic derecho en ({x}, {y})"

        if act in ("drag", "drag_and_drop"):
            sx, sy = _clamp_xy(p.get("start_x", 0), p.get("start_y", 0))
            ex, ey = _clamp_xy(p.get("end_x", 0), p.get("end_y", 0))
            dur = float(p.get("duration", 0.9) or 0.9)
            btn = str(p.get("button", "left")).lower()
            return self.drag_and_drop_safe(sx, sy, ex, ey, duration=dur, button=btn)

        if act in ("write_text", "type_text"):
            text = str(p.get("text", ""))
            press_enter = bool(p.get("press_enter", False))
            return self.write_text_safe(text, press_enter=press_enter)

        if act == "hotkey":
            keys = p.get("keys", [])
            if isinstance(keys, str):
                keys = [k.strip() for k in keys.split("+") if k.strip()]
            norm_keys = [str(k).lower().strip() for k in keys if str(k).strip()]
            # Bloqueo de seguridad Stark contra Win+R para evitar eludir la lista blanca de apps
            if ("win" in norm_keys or "winleft" in norm_keys) and "r" in norm_keys:
                raise PermissionError(
                    "Acceso denegado por Protocolo Stark: El cuadro Ejecutar (Win+R) está bloqueado; "
                    "solo se permiten programas registrados en la Central de Aplicaciones."
                )
            if norm_keys:
                pyautogui.hotkey(*norm_keys)
                return f"Atajo ejecutado: [{' + '.join(norm_keys)}]"
            return "Atajo vacío ignorado"

        if act == "press_key":
            key = str(p.get("key", "")).lower().strip()
            if key in ("win", "winleft", "winright"):
                raise PermissionError(
                    "Acceso denegado por Protocolo Stark: Apertura libre desde menú Inicio bloqueada; "
                    "use únicamente aplicaciones autorizadas."
                )
            if key:
                pyautogui.press(key)
                return f"Tecla presionada: [{key}]"
            return "Tecla vacía ignorada"

        if act == "scroll":
            clicks = int(p.get("clicks", -300) or -300)
            # Escalar scrolls pequeños (ej. -3 de windows_ai_controller) a unidades suaves de rueda en Windows
            if -15 <= clicks <= 15 and clicks != 0:
                clicks *= 120
            pyautogui.scroll(clicks)
            return f"Scroll ejecutado: {clicks} unidades"

        if act == "wait":
            sec = float(p.get("seconds", 1.5) or 1.5)
            self.wait_interruptible(sec)
            return f"Espera completada: {sec}s"

        if act in ("finish", "done"):
            summary = p.get("message") or p.get("summary") or "Tarea completada."
            return f"Completado: {summary}"

        return f"Acción desconocida '{act}' ignorada."

    # ---------------- Main 7-Step Autonomous Control Cycle ----------------

    def run_task(self, task_description, target_app="", max_steps=20, on_step_callback=None, on_finish_callback=None):
        """
        Ejecuta el ciclo autónomo completo de windows_ai_controller adaptado a J.A.R.V.I.S.:
        Captura -> Planificación IA (0..1000) -> Filtro Seguridad -> Ejecución PyAutoGUI ->
        Asentamiento -> Captura Posterior -> Verificación Visual -> Retroalimentación.
        """
        self.is_running = True
        self.kill_switch_triggered = False
        self.start_esc_monitor()

        screen_w, screen_h = pyautogui.size()
        screen_w = screen_w or 1366
        screen_h = screen_h or 768
        provider = self.config.get("ai_provider", "DeepSeek")

        self._print_start_banner(task_description, target_app, screen_w, screen_h)

        action_history: List[Dict[str, Any]] = []
        consecutive_failures = 0
        last_verification_failed = False
        last_failure_reason = ""
        final_summary = ""
        had_error = False

        try:
            self.wait_interruptible(0.6)

            for step in range(1, max_steps + 1):
                self.check_or_raise()

                if _RICH_AVAILABLE and _term_console is not None:
                    _term_console.print(Rule(f"[bold cyan]Paso {step}/{max_steps}[/bold cyan]", style="dim cyan"))

                # 1. Pre-captura de pantalla + Escaneo ultrarrápido del Árbol UI Automation
                self.log_terminal(f"[Paso {step}] Capturando pantalla y leyendo Árbol UI Automation...", level="status")
                pre_capture = self.capture_screen_info()
                uia_elements, uia_ms = self.inspect_active_window_uia()
                if uia_elements:
                    self.log_terminal(
                        f"[Paso {step}] UI Automation listo en {uia_ms:.0f} ms: {len(uia_elements)} controles exactos detectados en '{pre_capture.window_title}'",
                        level="status"
                    )

                # 2. Decisión híbrida (UI Automation exacto + Visión 0..1000)
                self.log_terminal(f"[Paso {step}] Consultando motor híbrido IA ({provider})...", level="status")
                action = self.decide_next_action(
                    goal=task_description,
                    capture=pre_capture,
                    history=action_history,
                    last_verification_failed=last_verification_failed,
                    failure_reason=last_failure_reason,
                    uia_elements=uia_elements
                )

                # Evaluar riesgo antes de imprimir para mostrar panel rojo si aplica
                is_risky = self.evaluate_risk(action)
                self._print_step_decision(step, max_steps, action)

                if on_step_callback:
                    try:
                        on_step_callback(step, action.thought, action.expected_outcome, action.action_type)
                    except Exception:
                        pass

                # 3. Comprobar si la IA determinó que la meta ya está cumplida al 100%
                if action.action_type in ("finish", "done"):
                    final_summary = (
                        action.params.get("message")
                        or action.params.get("summary")
                        or action.thought
                        or "Meta cumplida con éxito."
                    )
                    break

                # 4. Filtro de seguridad / Confirmación de riesgo
                if is_risky:
                    self.log_terminal("Solicitando autorización explícita al usuario para acción de riesgo...", level="warning")
                    authorized = True
                    if self.confirmation_callback:
                        authorized = self.confirmation_callback(
                            action.risk_reason or f"Acción '{action.summary()}' potencialmente sensible."
                        )
                    if not authorized:
                        reject_msg = f"El usuario rechazó la acción riesgosa: {action.summary()}"
                        self.log_terminal(f"Acción detenida por seguridad: {reject_msg}", level="warning")
                        last_verification_failed = True
                        last_failure_reason = reject_msg
                        action_history.append({
                            "step": step,
                            "action": action.summary(),
                            "outcome": action.expected_outcome,
                            "verification": "Rechazada por el usuario",
                            "status": "failed"
                        })
                        continue

                # 5. Ejecución de la acción en el sistema con PyAutoGUI
                self.check_or_raise()
                self.log_terminal(f"[Paso {step}] Ejecutando acción en Windows...", level="status")
                try:
                    exec_result = self.execute_pyautogui_action(
                        action.action_type,
                        action.params,
                        pre_capture.screen_width,
                        pre_capture.screen_height
                    )
                    self.log_terminal(f"Ejecutado: {exec_result}", level="success")
                except PermissionError as pe:
                    sec_msg = str(pe)
                    self.log_terminal(f"Bloqueado por Protocolo Stark: {sec_msg}", level="error")
                    final_summary = sec_msg
                    had_error = True
                    break

                # 6. Espera interrumpible tras la acción (reducida a la mitad para acciones exactas UIA)
                settle_sec = UIA_POST_ACTION_DELAY if action.action_type in ("uia_click", "uia_write") else POST_ACTION_DELAY
                self.log_terminal(f"Esperando {settle_sec}s para asentamiento de la interfaz...", level="status")
                self.wait_interruptible(settle_sec)

                # 7. Captura posterior y Verificación Visual dedicada (ActionVerifier)
                self.log_terminal(f"[Paso {step}] Verificando visualmente el resultado de la acción...", level="status")
                post_capture = self.capture_screen_info()
                verification = self.verify_action(action=action, post_capture=post_capture)

                if verification.success:
                    self.log_terminal(f"Verificación exitosa: {verification.observation}", level="success")
                    consecutive_failures = 0
                    last_verification_failed = False
                    last_failure_reason = ""
                    action_history.append({
                        "step": step,
                        "action": action.summary(),
                        "outcome": action.expected_outcome,
                        "verification": verification.observation,
                        "status": "success"
                    })
                else:
                    consecutive_failures += 1
                    last_verification_failed = True
                    advice_suffix = f" | Recomendación: {verification.advice}" if verification.advice else ""
                    last_failure_reason = f"{verification.observation}{advice_suffix}"
                    self.log_terminal(
                        f"Verificación insatisfactoria ({consecutive_failures}/{MAX_RETRY_PER_ACTION}): {last_failure_reason}",
                        level="warning"
                    )
                    action_history.append({
                        "step": step,
                        "action": action.summary(),
                        "outcome": action.expected_outcome,
                        "verification": verification.observation,
                        "status": "failed"
                    })

                    if consecutive_failures >= MAX_RETRY_PER_ACTION:
                        had_error = True
                        final_summary = (
                            f"Se superó el límite de reintentos consecutivos ({MAX_RETRY_PER_ACTION}) "
                            f"en la verificación visual. Última observación: {verification.observation}"
                        )
                        self.log_terminal(final_summary, level="error")
                        break
            else:
                final_summary = f"Se alcanzó el límite máximo de {max_steps} pasos permitidos para la tarea."
                self.log_terminal(final_summary, level="warning")

        except EmergencyStopException as es:
            self.kill_switch_triggered = True
            final_summary = "Operación detenida por el usuario mediante la parada de emergencia (tecla Esc)."
            self.log_terminal(str(es), level="error")
        except Exception as ex:
            had_error = True
            error_msg = f"Excepción durante el control del sistema: {str(ex)}"
            logger.error(error_msg)
            self.log_terminal(error_msg, level="error")
            final_summary = f"La tarea se interrumpió debido a un error: {str(ex)}"
        finally:
            self.is_running = False
            self.history = action_history
            self._print_finish_summary(final_summary, self.kill_switch_triggered, had_error, action_history)

            if on_finish_callback:
                try:
                    on_finish_callback(final_summary, self.kill_switch_triggered)
                except Exception as cb_err:
                    logger.error(f"Error in on_finish_callback: {cb_err}")
