import os
import sys
import re
import math
import json
import webbrowser
import threading
import logging
import requests
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox
import customtkinter as ctk
from PIL import Image

# Import local modules
from config_manager import load_config, save_config
from gemini_client import JarvisAI
from deepseek_client import JarvisDeepSeekAI
from computer_controller import ComputerAgent
from memory_scheduler import UserMemoryStore, ScheduleManager, ConversationHistoryStore
from cad_generator import CADGeneratorEngine
from viewer_3d import Interactive3DPreview

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    from rich.console import Console as _RichConsole
    from rich.panel import Panel as _RichPanel
    from rich.logging import RichHandler as _RichHandler
    from rich.markup import escape as _rich_escape
    from rich import box as _rich_box
    _JARVIS_CONSOLE = _RichConsole(highlight=False)
    logging.basicConfig(
        level=logging.INFO,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[_RichHandler(console=_JARVIS_CONSOLE, rich_tracebacks=True, show_path=False)]
    )
except ImportError:
    _JARVIS_CONSOLE = None
    _rich_escape = lambda s: str(s)
    logging.basicConfig(level=logging.INFO)

logger = logging.getLogger("jarvis_app")

# Set customtkinter appearance
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")  # Default theme, we will customize colors


class MarkdownBubbleText(tk.Text):
    """
    Lightweight rich-text Markdown renderer for J.A.R.V.I.S. chat bubbles.
    Renders **bold**, *italic*, ***bold-italic***, `inline code`, ```code blocks```,
    headings (# / ## / ###), bullet/numbered lists, blockquotes, and [links](url)
    without displaying raw Markdown asterisks or backticks.
    """

    _CODE_SPAN_RE = re.compile(r"(`[^`\n]+`)")
    _LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
    _BOLD_ITALIC_RE = re.compile(r"(\*\*\*(.+?)\*\*\*|___(.+?)___)")
    _BOLD_RE = re.compile(r"(\*\*(.+?)\*\*|__(.+?)__)")
    _ITALIC_RE = re.compile(r"((?<!\*)\*([^*\n]+?)\*(?!\*)|(?<!\w)_([^_\n]+?)_(?!\w))")
    _HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
    _BULLET_RE = re.compile(r"^(\s*)[-*•]\s+(.*)$")
    _NUMBERED_RE = re.compile(r"^(\s*)(\d+\.)\s+(.*)$")
    _QUOTE_RE = re.compile(r"^>\s?(.*)$")
    _HR_RE = re.compile(r"^\s*([-*_])\1{2,}\s*$")

    def __init__(
        self,
        master,
        markdown_text: str,
        pt_size: int = 13,
        wrap_px: int = 550,
        bg_color: str = "#0d1b2a",
        fg_color: str = "#ffffff",
        accent_color: str = "#00e5ff",
        scroll_canvas=None,
        on_double_click=None,
    ):
        self._raw_markdown = str(markdown_text or "")
        self._pt_size = max(10, min(22, int(pt_size or 13)))
        self._wrap_px = max(160, int(wrap_px or 550))
        self._bg_color = bg_color
        self._fg_color = fg_color
        self._accent_color = accent_color
        self._scroll_canvas = scroll_canvas
        self._logical_lines = []
        self._link_counter = 0

        try:
            self._scale = float(ctk.ScalingTracker.get_widget_scaling(master))
        except Exception:
            self._scale = 1.0

        self._init_fonts()

        super().__init__(
            master,
            wrap="word",
            bg=self._bg_color,
            fg=self._fg_color,
            font=self._font_normal,
            borderwidth=0,
            highlightthickness=0,
            relief="flat",
            padx=0,
            pady=0,
            spacing1=1,
            spacing2=2,
            spacing3=1,
            cursor="arrow",
            exportselection=True,
            selectbackground="#1b4f72",
            selectforeground="#ffffff",
            insertbackground=self._bg_color,
        )

        self._configure_tags()
        self._render_markdown()
        self._recompute_geometry()

        # Forward mouse wheel scrolling smoothly to the parent CTkScrollableFrame canvas
        self.bind("<MouseWheel>", self._on_mousewheel)
        if on_double_click is not None:
            self.bind("<Double-1>", on_double_click)

    def _px(self, pt: float) -> int:
        return -max(9, int(round(pt * self._scale)))

    def _init_fonts(self):
        pt = self._pt_size
        code_pt = max(9, pt - 1)
        self._font_normal = tkfont.Font(family="Segoe UI", size=self._px(pt), weight="normal", slant="roman")
        self._font_bold = tkfont.Font(family="Segoe UI", size=self._px(pt), weight="bold", slant="roman")
        self._font_italic = tkfont.Font(family="Segoe UI", size=self._px(pt), weight="normal", slant="italic")
        self._font_bold_italic = tkfont.Font(family="Segoe UI", size=self._px(pt), weight="bold", slant="italic")
        self._font_code = tkfont.Font(family="Consolas", size=self._px(code_pt), weight="normal")
        self._font_h1 = tkfont.Font(family="Segoe UI", size=self._px(pt + 4), weight="bold")
        self._font_h2 = tkfont.Font(family="Segoe UI", size=self._px(pt + 2), weight="bold")
        self._font_h3 = tkfont.Font(family="Segoe UI", size=self._px(pt + 1), weight="bold")

    def _update_fonts_in_place(self):
        pt = self._pt_size
        code_pt = max(9, pt - 1)
        self._font_normal.configure(size=self._px(pt))
        self._font_bold.configure(size=self._px(pt))
        self._font_italic.configure(size=self._px(pt))
        self._font_bold_italic.configure(size=self._px(pt))
        self._font_code.configure(size=self._px(code_pt))
        self._font_h1.configure(size=self._px(pt + 4))
        self._font_h2.configure(size=self._px(pt + 2))
        self._font_h3.configure(size=self._px(pt + 1))

    def _configure_tags(self):
        indent_px = int(round(16 * self._scale))
        code_pad_px = int(round(10 * self._scale))
        self.tag_configure("bold", font=self._font_bold, foreground="#ffffff")
        self.tag_configure("italic", font=self._font_italic, foreground=self._fg_color)
        self.tag_configure("bold_italic", font=self._font_bold_italic, foreground="#ffffff")
        self.tag_configure("code", font=self._font_code, background="#071322", foreground="#00e5ff")
        self.tag_configure(
            "code_block",
            font=self._font_code,
            background="#060d18",
            foreground="#7bed9f",
            lmargin1=code_pad_px,
            lmargin2=code_pad_px,
            rmargin=code_pad_px,
            spacing1=3,
            spacing3=3,
        )
        self.tag_configure("h1", font=self._font_h1, foreground=self._accent_color, spacing1=5, spacing3=3)
        self.tag_configure("h2", font=self._font_h2, foreground=self._accent_color, spacing1=4, spacing3=2)
        self.tag_configure("h3", font=self._font_h3, foreground="#48dbfb", spacing1=3, spacing3=2)
        self.tag_configure("bullet_prefix", font=self._font_bold, foreground=self._accent_color)
        self.tag_configure("list_item", lmargin2=indent_px)
        self.tag_configure("quote_bar", font=self._font_bold, foreground=self._accent_color)
        self.tag_configure("quote_text", font=self._font_italic, foreground="#b8c6db", lmargin2=indent_px)
        self.tag_configure("hr", foreground="#2f3e56")

    def _emit_styled_span(self, text: str, active_tags: tuple):
        """Recursively parses inline Markdown (**bold**, *italic*, ***both***, `code`, [link](url))."""
        if not text:
            return

        # 1. Split out literal `code` spans first so asterisks/underscores inside code are untouched
        parts = self._CODE_SPAN_RE.split(text)
        if len(parts) > 1:
            for idx, part in enumerate(parts):
                if not part:
                    continue
                if idx % 2 == 1 and part.startswith("`") and part.endswith("`") and len(part) >= 2:
                    self.insert("end", part[1:-1], active_tags + ("code",))
                else:
                    self._emit_styled_span(part, active_tags)
            return

        # 2. Find earliest inline token among links, ***bold+italic***, **bold**, *italic*
        candidates = []
        m_lnk = self._LINK_RE.search(text)
        if m_lnk:
            candidates.append((m_lnk.start(), "link", m_lnk))
        m_bi = self._BOLD_ITALIC_RE.search(text)
        if m_bi:
            candidates.append((m_bi.start(), "bold_italic", m_bi))
        m_b = self._BOLD_RE.search(text)
        if m_b:
            candidates.append((m_b.start(), "bold", m_b))
        m_i = self._ITALIC_RE.search(text)
        if m_i:
            candidates.append((m_i.start(), "italic", m_i))

        if not candidates:
            # Merge bold + italic into bold_italic tag so Tkinter applies both weight and slant
            final_tags = self._normalize_style_tags(active_tags)
            self.insert("end", text, final_tags)
            return

        candidates.sort(key=lambda item: item[0])
        _, kind, match = candidates[0]

        if match.start() > 0:
            self.insert("end", text[:match.start()], self._normalize_style_tags(active_tags))

        if kind == "link":
            label, url = match.group(1), match.group(2)
            self._link_counter += 1
            link_tag = f"md_link_{self._link_counter}"
            self.tag_configure(link_tag, foreground="#00e5ff", underline=True, font=self._font_bold)
            self.tag_bind(link_tag, "<Enter>", lambda e: self.configure(cursor="hand2"))
            self.tag_bind(link_tag, "<Leave>", lambda e: self.configure(cursor="arrow"))
            self.tag_bind(link_tag, "<Button-1>", lambda e, u=url: webbrowser.open(u))
            self.insert("end", label, self._normalize_style_tags(active_tags) + (link_tag,))
        elif kind == "bold_italic":
            inner = match.group(2) if match.group(2) is not None else match.group(3)
            self._emit_styled_span(inner, active_tags + ("bold", "italic"))
        elif kind == "bold":
            inner = match.group(2) if match.group(2) is not None else match.group(3)
            self._emit_styled_span(inner, active_tags + ("bold",))
        elif kind == "italic":
            inner = match.group(2) if match.group(2) is not None else match.group(3)
            self._emit_styled_span(inner, active_tags + ("italic",))

        if match.end() < len(text):
            self._emit_styled_span(text[match.end():], active_tags)

    @staticmethod
    def _normalize_style_tags(tags: tuple) -> tuple:
        tag_set = set(tags)
        out = [t for t in tags if t not in ("bold", "italic", "bold_italic")]
        if ("bold" in tag_set and "italic" in tag_set) or "bold_italic" in tag_set:
            out.append("bold_italic")
        elif "bold" in tag_set:
            out.append("bold")
        elif "italic" in tag_set:
            out.append("italic")
        return tuple(out)

    def _render_markdown(self):
        self.configure(state="normal")
        self.delete("1.0", "end")
        self._logical_lines = []

        raw = self._raw_markdown.replace("\r\n", "\n").strip("\n")
        lines = raw.split("\n")

        in_code_block = False
        code_buffer = []
        first_visual_line = True

        def emit_newline():
            nonlocal first_visual_line
            if not first_visual_line:
                self.insert("end", "\n")
            first_visual_line = False

        for line in lines:
            stripped = line.strip()
            if stripped.startswith("```"):
                if not in_code_block:
                    in_code_block = True
                    code_buffer = []
                else:
                    in_code_block = False
                    code_txt = "\n".join(code_buffer)
                    if code_txt:
                        emit_newline()
                        self.insert("end", code_txt, ("code_block",))
                        self._logical_lines.extend(code_buffer)
                    code_buffer = []
                continue

            if in_code_block:
                code_buffer.append(line)
                continue

            emit_newline()

            if not stripped:
                self._logical_lines.append("")
                continue

            if self._HR_RE.match(stripped):
                hr_str = "────────────────────────"
                self.insert("end", hr_str, ("hr",))
                self._logical_lines.append(hr_str)
                continue

            m_h = self._HEADING_RE.match(line)
            if m_h:
                level = len(m_h.group(1))
                h_txt = m_h.group(2).strip()
                h_tag = "h1" if level == 1 else ("h2" if level == 2 else "h3")
                start_idx = self.index("end-1c")
                self._emit_styled_span(h_txt, (h_tag,))
                self.tag_add(h_tag, start_idx, "end-1c")
                self._logical_lines.append(self._strip_inline_markers(h_txt) + "    ")
                continue

            m_q = self._QUOTE_RE.match(line)
            if m_q:
                q_txt = m_q.group(1)
                self.insert("end", "▎ ", ("quote_bar",))
                self._emit_styled_span(q_txt, ("quote_text",))
                self._logical_lines.append("▎ " + self._strip_inline_markers(q_txt))
                continue

            m_bul = self._BULLET_RE.match(line)
            if m_bul:
                indent_spaces = "  " * (len(m_bul.group(1)) // 2)
                item_txt = m_bul.group(2)
                prefix = f"{indent_spaces}• "
                self.insert("end", prefix, ("bullet_prefix", "list_item"))
                self._emit_styled_span(item_txt, ("list_item",))
                self._logical_lines.append(prefix + self._strip_inline_markers(item_txt))
                continue

            m_num = self._NUMBERED_RE.match(line)
            if m_num:
                indent_spaces = "  " * (len(m_num.group(1)) // 2)
                num_lbl = m_num.group(2)
                item_txt = m_num.group(3)
                prefix = f"{indent_spaces}{num_lbl} "
                self.insert("end", prefix, ("bullet_prefix", "list_item"))
                self._emit_styled_span(item_txt, ("list_item",))
                self._logical_lines.append(prefix + self._strip_inline_markers(item_txt))
                continue

            self._emit_styled_span(line, ())
            self._logical_lines.append(self._strip_inline_markers(line))

        # Flush unclosed code block if the AI forgot the closing fence
        if in_code_block and code_buffer:
            emit_newline()
            self.insert("end", "\n".join(code_buffer), ("code_block",))
            self._logical_lines.extend(code_buffer)

        self.configure(state="disabled")

    @classmethod
    def _strip_inline_markers(cls, text: str) -> str:
        s = cls._LINK_RE.sub(r"\1", text)
        s = re.sub(r"(\*\*\*|___|\*\*|__|`)", "", s)
        s = re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)", r"\1", s)
        s = re.sub(r"(?<!\w)_([^_\n]+?)_(?!\w)", r"\1", s)
        return s

    def _recompute_geometry(self):
        wrap_px_scaled = max(140, int(round(self._wrap_px * self._scale)))
        char_px = max(5, self._font_normal.measure("n"))

        longest_px = 30
        for ln in self._logical_lines:
            w = self._font_bold.measure(ln)
            if w > longest_px:
                longest_px = w

        # Hug short messages tightly while capping wide paragraphs at wrap_px_scaled
        target_px = min(max(longest_px + int(14 * self._scale), char_px * 4), wrap_px_scaled)
        char_w = max(4, int(math.ceil(target_px / char_px)))

        avail_line_px = max(40, char_w * char_px - int(6 * self._scale))
        est_lines = 0
        for ln in (self._logical_lines or [""]):
            if not ln:
                est_lines += 1
            else:
                ln_px = self._font_bold.measure(ln)
                est_lines += max(1, int(math.ceil(ln_px / avail_line_px)))

        self.configure(width=char_w, height=max(1, est_lines))
        self.after(20, self._sync_exact_display_lines)

    def _sync_exact_display_lines(self):
        try:
            if not self.winfo_exists():
                return
            res = self.count("1.0", "end-1c", "displaylines")
            if res and res[0] is not None:
                # count("1.0", "end-1c", "displaylines") returns newlines/wraps BEFORE the last line, so total = res[0] + 1
                exact_h = max(1, int(res[0]) + 1)
                if int(self.cget("height")) != exact_h:
                    self.configure(height=exact_h)
        except Exception:
            pass

    def set_font_size(self, pt_size: int):
        self._pt_size = max(10, min(22, int(pt_size or 13)))
        self._update_fonts_in_place()
        self._recompute_geometry()

    def set_wrap_px(self, wrap_px: int):
        self._wrap_px = max(160, int(wrap_px or 550))
        self._recompute_geometry()

    def _on_mousewheel(self, event):
        if self._scroll_canvas is not None:
            try:
                units = int(-1 * (event.delta / 120))
                if units != 0:
                    self._scroll_canvas.yview_scroll(units, "units")
                return "break"
            except Exception:
                pass
        return None

class ImageToModelWindow(ctk.CTkToplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Image to model (Trippo 3d)")
        self.geometry("900x600")
        self.minsize(520, 420)
        self.resizable(True, True)
        
        # Ensure it appears on top and holds focus
        self.transient(parent)
        self.grab_set()
        
        # State
        self.image_path = None
        self.generating = False
        
        # Directory configuration
        self.models_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
        os.makedirs(self.models_dir, exist_ok=True)
        
        # Layout splits: 2 columns
        self.grid_columnconfigure(0, weight=1) # Left side (inputs/creation)
        self.grid_columnconfigure(1, weight=1) # Right side (list of models)
        self.grid_rowconfigure(0, weight=1)
        
        # LEFT PANEL
        left_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541")
        left_f.grid(row=0, column=0, sticky="nsew", padx=15, pady=15)
        left_f.grid_columnconfigure(0, weight=1)
        left_f.pack_propagate(False)
        
        # Left Header
        lbl_l_title = ctk.CTkLabel(left_f, text="NÚCLEO TRIPO3D", font=("Segoe UI", 16, "bold"), text_color="#00ffcc")
        lbl_l_title.pack(anchor="w", padx=20, pady=(20, 10))
        
        # Form Container
        form_f = ctk.CTkFrame(left_f, fg_color="transparent")
        form_f.pack(fill="both", expand=True, padx=20, pady=(0, 20))
        
        # Tripo3D API Key Entry
        lbl_key = ctk.CTkLabel(form_f, text="Tripo3D API Key:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_key.pack(anchor="w", pady=(5, 2))
        
        self.ent_tripo_key = ctk.CTkEntry(form_f, placeholder_text="tsk_...", show="*", width=380)
        self.ent_tripo_key.pack(anchor="w", pady=(0, 10))
        self.ent_tripo_key.insert(0, self.parent.config.get("tripo_api_key", ""))
        
        # Model Name Entry
        lbl_name = ctk.CTkLabel(form_f, text="Nombre del Modelo:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_name.pack(anchor="w", pady=(5, 2))
        
        self.ent_name = ctk.CTkEntry(form_f, placeholder_text="ej. reactor_arc", width=380)
        self.ent_name.pack(anchor="w", pady=(0, 10))
        
        # Dotted/solid Attachment box for image
        lbl_att = ctk.CTkLabel(form_f, text="Imagen de Referencia:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_att.pack(anchor="w", pady=(5, 2))
        
        self.preview_frame = ctk.CTkFrame(form_f, fg_color="#03071e", border_width=1, border_color="#3a0ca3", height=150)
        self.preview_frame.pack(fill="x", pady=(0, 15))
        self.preview_frame.pack_propagate(False)
        
        self.lbl_preview = ctk.CTkLabel(
            self.preview_frame,
            text="📷 Clic para adjuntar boceto con crayón, imagen o blueprint\n(Soporta PNG, JPG, WEBP)",
            font=("Segoe UI", 11, "italic"),
            text_color="#718093"
        )
        self.lbl_preview.pack(expand=True)
        
        # Bind preview box to open file picker
        def pick_img(event):
            self.select_image()
        self.preview_frame.bind("<Button-1>", pick_img)
        self.lbl_preview.bind("<Button-1>", pick_img)
        
        # Create Model button
        self.btn_create = ctk.CTkButton(
            form_f, text="Crear Modelo 3D", font=("Segoe UI", 13, "bold"),
            fg_color="#00ffcc", hover_color="#00b894", text_color="#03071e",
            height=36, command=self.start_generation
        )
        self.btn_create.pack(fill="x", pady=(5, 10))
        
        # Progress Bar and Status Label
        self.status_lbl = ctk.CTkLabel(form_f, text="Estado: Listo", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2")
        self.status_lbl.pack(anchor="w", pady=(5, 2))
        
        self.progress_bar = ctk.CTkProgressBar(form_f, progress_color="#00ffcc", fg_color="#1c2541")
        self.progress_bar.set(0)
        self.progress_bar.pack(fill="x", pady=(0, 10))
        
        # RIGHT PANEL (3D Interactive Preview + List of Models)
        self.selected_model_path = None
        self._model_card_refs = []

        right_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541")
        right_f.grid(row=0, column=1, sticky="nsew", padx=15, pady=15)
        right_f.grid_columnconfigure(0, weight=1)
        right_f.grid_rowconfigure(0, weight=0)  # Header
        right_f.grid_rowconfigure(1, weight=0)  # 3D Preview Viewport
        right_f.grid_rowconfigure(2, weight=1)  # Scroll list
        right_f.grid_rowconfigure(3, weight=0)  # Bottom buttons
        right_f.pack_propagate(False)
        
        # Right Header
        lbl_r_title = ctk.CTkLabel(right_f, text="MODELOS GENERADOS", font=("Segoe UI", 16, "bold"), text_color="#00ffcc")
        lbl_r_title.grid(row=0, column=0, sticky="w", padx=20, pady=(18, 8))

        # Interactive 3D Preview with Fullscreen Window Button
        self.viewer_3d = Interactive3DPreview(
            right_f,
            height=215,
            show_fullscreen_btn=True,
            fullscreen_parent=self
        )
        self.viewer_3d.grid(row=1, column=0, sticky="ew", padx=15, pady=(0, 10))
        
        # Scrollable container for items
        self.scroll_models = ctk.CTkScrollableFrame(right_f, fg_color="#03071e", border_width=1, border_color="#1c2541")
        self.scroll_models.grid(row=2, column=0, sticky="nsew", padx=15, pady=(0, 12))
        self.scroll_models.grid_columnconfigure(0, weight=1)
        
        # Bottom control to open models folder
        self.btn_open_folder = ctk.CTkButton(
            right_f, text="📁 Abrir Carpeta de Modelos", font=("Segoe UI", 11, "bold"),
            fg_color="#1c2541", hover_color="#3a0ca3", text_color="#ffffff",
            height=30, command=self.open_models_directory
        )
        self.btn_open_folder.grid(row=3, column=0, sticky="ew", padx=15, pady=(0, 15))
        
        # Initial render of models
        self.refresh_models_list()
        
    def select_image(self):
        if self.generating:
            return
        path = filedialog.askopenfilename(
            title="Seleccionar Imagen de Referencia",
            filetypes=[("Image Files", "*.png *.jpg *.jpeg *.webp")]
        )
        if not path:
            return
        self.image_path = path
        try:
            pil_img = Image.open(path)
            pil_img.thumbnail((200, 110))
            self.photo = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=pil_img.size)
            self.lbl_preview.configure(image=self.photo, text="")
        except Exception:
            self.lbl_preview.configure(text=os.path.basename(path))
            
    def open_models_directory(self):
        try:
            os.startfile(self.models_dir)
        except Exception as e:
            messagebox.showerror("Error", f"No se pudo abrir el directorio: {e}")
            
    def select_and_preview_model(self, filepath):
        if not filepath or not os.path.exists(filepath):
            return
        self.selected_model_path = filepath
        for p, card_w in self._model_card_refs:
            try:
                if card_w.winfo_exists():
                    card_w.configure(border_color="#00e5ff" if p == filepath else "#1c2541")
            except Exception:
                pass
        self.viewer_3d.load_model(filepath, up_axis="auto")

    def refresh_models_list(self):
        # Clear list
        for w in self.scroll_models.winfo_children():
            w.destroy()
        self._model_card_refs = []

        import glob, time
        # Discover per-model subfolders (models/<nombre>/*.glb) + legacy flat models/*.glb
        sub_glbs = [
            p for p in glob.glob(os.path.join(self.models_dir, "*", "*.glb"))
            if not os.path.exists(os.path.splitext(p)[0] + ".step")
        ]
        flat_glbs = glob.glob(os.path.join(self.models_dir, "*.glb"))
        files = list({os.path.normcase(os.path.abspath(p)): p for p in (sub_glbs + flat_glbs)}.values())

        # Sort by modification time (newest first)
        files.sort(key=os.path.getmtime, reverse=True)

        if not files:
            lbl_empty = ctk.CTkLabel(
                self.scroll_models,
                text="No hay modelos 3D generados en la carpeta.",
                font=("Segoe UI", 11, "italic"),
                text_color="#718093"
            )
            lbl_empty.pack(pady=40)
            return

        if self.selected_model_path is None or not os.path.exists(self.selected_model_path):
            self.selected_model_path = files[0]
            self.after(50, lambda p=files[0]: self.viewer_3d.load_model(p, up_axis="auto"))

        for path in files:
            parent_folder = os.path.dirname(path)
            is_subfolder = os.path.abspath(parent_folder) != os.path.abspath(self.models_dir)
            display_name = os.path.basename(parent_folder) if is_subfolder else os.path.basename(path)
            size_kb = os.path.getsize(path) / 1024.0
            mtime = os.path.getmtime(path)
            date_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime))
            is_sel = (path == self.selected_model_path)

            card = ctk.CTkFrame(
                self.scroll_models,
                fg_color="#0b132b",
                border_width=1,
                border_color="#00e5ff" if is_sel else "#1c2541",
                height=54,
                cursor="hand2"
            )
            card.pack(fill="x", pady=4, padx=5)
            card.pack_propagate(False)
            self._model_card_refs.append((path, card))

            info_f = ctk.CTkFrame(card, fg_color="transparent", cursor="hand2")
            info_f.pack(side="left", fill="both", expand=True, padx=10, pady=5)

            lbl_name = ctk.CTkLabel(info_f, text=display_name, font=("Segoe UI", 12, "bold"), text_color="#ffffff", cursor="hand2")
            lbl_name.pack(anchor="w")

            lbl_info = ctk.CTkLabel(info_f, text=f"{date_str} | {size_kb:.1f} KB", font=("Consolas", 9), text_color="#718093", cursor="hand2")
            lbl_info.pack(anchor="w")

            for clickable in (card, info_f, lbl_name, lbl_info):
                clickable.bind("<Button-1>", lambda e, p=path: self.select_and_preview_model(p))

            btns_f = ctk.CTkFrame(card, fg_color="transparent")
            btns_f.pack(side="right", padx=8, pady=12)

            if is_subfolder:
                ctk.CTkButton(
                    btns_f, text="📁", font=("Segoe UI", 10),
                    fg_color="#1c2541", hover_color="#3a0ca3", text_color="#ffffff",
                    width=30, height=24,
                    command=lambda d=parent_folder: self.open_model_file(d)
                ).pack(side="left", padx=2)

            btn_play = ctk.CTkButton(
                btns_f, text="Abrir", font=("Segoe UI", 10, "bold"),
                fg_color="#00ffcc", hover_color="#00b894", text_color="#03070e",
                width=54, height=24,
                command=lambda p=path: self.open_model_file(p)
            )
            btn_play.pack(side="left", padx=2)
            
    def open_model_file(self, filepath):
        try:
            os.startfile(filepath)
        except Exception as e:
            messagebox.showerror("Error", f"No se pudo abrir el archivo de modelo: {e}")
            
    def start_generation(self):
        if self.generating:
            return
            
        api_key = self.ent_tripo_key.get().strip()
        proj_name = self.ent_name.get().strip()
        
        if not api_key:
            messagebox.showerror("Error", "Por favor ingrese su API Key de Tripo3D.")
            return
        if not proj_name:
            messagebox.showerror("Error", "Por favor ingrese el nombre del modelo.")
            return
        if not self.image_path:
            messagebox.showerror("Error", "Por favor adjunte una imagen de referencia.")
            return
            
        # Strip extension if written
        if proj_name.lower().endswith(".glb"):
            proj_name = proj_name[:-4]
            
        self.generating = True
        self.btn_create.configure(state="disabled", text="PROCESANDO...")
        
        # Start worker thread
        threading.Thread(
            target=self.generation_worker,
            args=(api_key, proj_name, self.image_path),
            daemon=True
        ).start()
        
    def generation_worker(self, api_key, proj_name, image_path):
        try:
            # 0. Save config
            self.parent.config["tripo_api_key"] = api_key
            save_config(self.parent.config)
            
            # 1. Upload File
            self.update_status("Subiendo imagen al servidor de Tripo3D...", 0.1)
            
            headers = {
                "Authorization": f"Bearer {api_key}"
            }
            
            with open(image_path, "rb") as f:
                files = {
                    "file": (os.path.basename(image_path), f, "image/png")
                }
                response = requests.post("https://openapi.tripo3d.ai/v3/files", headers=headers, files=files, timeout=60)
                
            if response.status_code != 200:
                raise Exception(f"Error de servidor al subir archivo ({response.status_code}): {response.text}")
                
            res_json = response.json()
            if res_json.get("code") != 0:
                raise Exception(f"Error Tripo API upload: {res_json.get('message', 'Desconocido')}")
                
            file_token = res_json.get("data", {}).get("file_token")
            if not file_token:
                raise Exception("No se recibió el token de archivo (file_token) del servidor.")
                
            # 2. Submit Generation Task
            self.update_status("Iniciando tarea de generación 3D...", 0.3)
            
            headers_json = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json"
            }
            ext = os.path.splitext(image_path)[1][1:].lower()
            if ext not in ("png", "jpg", "jpeg", "webp"):
                ext = "png"
            if ext == "jpeg":
                ext = "jpg"

            payload = {
                "file": {
                    "type": ext,
                    "file_token": file_token
                },
                "model": "v3.0-20250812"
            }
            
            task_resp = requests.post(
                "https://openapi.tripo3d.ai/v3/generation/image-to-model",
                headers=headers_json,
                json=payload,
                timeout=30
            )
            
            if task_resp.status_code != 200:
                raise Exception(f"Error de servidor al iniciar tarea ({task_resp.status_code}): {task_resp.text}")
                
            task_json = task_resp.json()
            if task_json.get("code") != 0:
                raise Exception(f"Error Tripo API task: {task_json.get('message', 'Desconocido')}")
                
            task_id = task_json.get("data", {}).get("task_id")
            if not task_id:
                raise Exception("No se recibió el task_id del servidor.")
                
            # 3. Polling task status
            self.update_status("Generando malla en la nube... (0%)", 0.4)
            
            model_url = None
            while True:
                time.sleep(2)
                
                check_resp = requests.get(
                    f"https://openapi.tripo3d.ai/v3/tasks/{task_id}",
                    headers=headers,
                    timeout=20
                )
                if check_resp.status_code != 200:
                    continue
                    
                check_json = check_resp.json()
                if check_json.get("code") != 0:
                    raise Exception(f"Error de polling Tripo API: {check_json.get('message')}")
                    
                task_data = check_json.get("data", {})
                status = task_data.get("status")
                progress = task_data.get("progress", 0)
                
                # Update status
                self.update_status(f"Generando malla en la nube... ({progress}%)", 0.4 + (progress / 100.0) * 0.4)
                
                if status == "success":
                    model_url = task_data.get("output", {}).get("model_url")
                    break
                elif status in ("failed", "cancelled", "banned"):
                    raise Exception(f"La tarea finalizó con estado: {status}.")
                    
            if not model_url:
                raise Exception("La tarea finalizó exitosamente pero no se encontró la URL del modelo.")
                
            # 4. Download Model
            self.update_status("Descargando archivo GLB generado...", 0.85)
            
            dl_resp = requests.get(model_url, timeout=120)
            if dl_resp.status_code != 200:
                raise Exception(f"Error al descargar el modelo GLB: HTTP {dl_resp.status_code}")
                
            # Create dedicated subfolder inside models/ (e.g. models/soporte de celular/)
            folder_clean = re.sub(r'[<>:"/\\|?*]+', "", proj_name).strip(" ._") or "modelo_3d"
            file_slug = re.sub(r"[^a-zA-Z0-9_\-]", "_", folder_clean).strip("_") or "modelo_3d"
            model_subdir = os.path.join(self.models_dir, folder_clean)
            os.makedirs(model_subdir, exist_ok=True)

            save_path = os.path.join(model_subdir, f"{file_slug}.glb")
            with open(save_path, "wb") as f_out:
                f_out.write(dl_resp.content)
            try:
                import shutil
                ref_ext = os.path.splitext(image_path)[1].lower() or ".png"
                shutil.copy2(image_path, os.path.join(model_subdir, f"referencia{ref_ext}"))
            except Exception:
                pass
                
            # 5. Done!
            self.update_status("¡Conversión completada con éxito!", 1.0)
            self.selected_model_path = save_path
            self.after(0, self.refresh_models_list)
            self.after(60, lambda p=save_path: self.select_and_preview_model(p))
            self.after(0, lambda: messagebox.showinfo("Tripo3D", f"¡Modelo '{folder_clean}' creado con éxito en models/{folder_clean}/!"))
            
        except Exception as e:
            self.update_status("Error en el proceso.", 0.0)
            self.after(0, lambda err=str(e): messagebox.showerror("Error de Conversión", f"Ocurrió un error en el pipeline:\n{err}"))
            
        finally:
            self.generating = False
            self.after(0, lambda: self.btn_create.configure(state="normal", text="Crear Modelo 3D"))
            
    def update_status(self, text, progress_val):
        self.after(0, lambda: self.status_lbl.configure(text=f"Estado: {text}"))
        self.after(0, lambda: self.progress_bar.set(progress_val))


class ImageToCADWindow(ctk.CTkToplevel):
    """
    Aplicación nativa 'Image to model (CAD)' con interfaz gemela a 'Image to model (Trippo 3d)'.
    Transforma bocetos a crayón, dibujos, blueprints o especificaciones en modelos CAD paramétricos
    (.STEP, .STL, .GLB y plano técnico de 4 vistas), operable tanto por el usuario como autónomamente por J.A.R.V.I.S.
    """
    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Image to model (CAD)")
        self.geometry("950x650")
        self.minsize(640, 480)
        self.resizable(True, True)

        # Bring cleanly to foreground without modal grab deadlock so J.A.R.V.I.S. ComputerAgent can operate it freely
        self.lift()
        self.focus_force()
        try:
            self.attributes("-topmost", True)
            self.after(350, lambda: self.winfo_exists() and self.attributes("-topmost", False))
        except Exception:
            pass

        self.image_path = None
        self.generating = False
        self.selected_step_path = None
        self._cad_card_refs = []

        self.models_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
        self.legacy_cad_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cad_models")
        os.makedirs(self.models_dir, exist_ok=True)

        # Layout splits: 2 columns matching ImageToModelWindow (Trippo 3d)
        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # ==========================================
        # LEFT PANEL (Inputs & Creation — Tripo style)
        # ==========================================
        left_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541")
        left_f.grid(row=0, column=0, sticky="nsew", padx=15, pady=15)
        left_f.grid_columnconfigure(0, weight=1)
        left_f.pack_propagate(False)

        hdr_row = ctk.CTkFrame(left_f, fg_color="transparent")
        hdr_row.pack(fill="x", padx=20, pady=(18, 6))
        ctk.CTkLabel(
            hdr_row,
            text="NÚCLEO CAD PARAMÉTRICO",
            font=("Segoe UI", 16, "bold"),
            text_color="#00ffcc"
        ).pack(side="left")
        ctk.CTkLabel(
            hdr_row,
            text="STEP • STL • GLB",
            font=("Consolas", 10, "bold"),
            text_color="#00e5ff"
        ).pack(side="right", pady=2)

        form_f = ctk.CTkFrame(left_f, fg_color="transparent")
        form_f.pack(fill="both", expand=True, padx=20, pady=(0, 15))

        # 1. Model Name Entry
        ctk.CTkLabel(form_f, text="Nombre del Modelo:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(anchor="w", pady=(4, 2))
        self.ent_name = ctk.CTkEntry(form_f, placeholder_text="ej. soporte_celular")
        self.ent_name.pack(fill="x", pady=(0, 8))

        # 2. Specifications / Dimensions Entry
        ctk.CTkLabel(
            form_f,
            text="Especificaciones / Medidas en mm (ej. soporte de celular, ángulos, grosor):",
            font=("Segoe UI", 11),
            text_color="#a5b1c2"
        ).pack(anchor="w", pady=(2, 2))
        self.ent_specs = ctk.CTkEntry(
            form_f,
            placeholder_text="ej. Soporte de celular 80mm ancho, ranura 15mm, ángulo 65° con pasacables"
        )
        self.ent_specs.pack(fill="x", pady=(0, 8))

        # 3. Reference Sketch / Crayon Drawing / Image / Blueprint Box
        ctk.CTkLabel(
            form_f,
            text="Boceto de Referencia (Crayón, Dibujo, Imagen o Blueprint):",
            font=("Segoe UI", 11),
            text_color="#a5b1c2"
        ).pack(anchor="w", pady=(2, 2))

        self.preview_frame = ctk.CTkFrame(form_f, fg_color="#03071e", border_width=1, border_color="#3a0ca3", height=145)
        self.preview_frame.pack(fill="x", pady=(0, 6))
        self.preview_frame.pack_propagate(False)

        self.lbl_preview = ctk.CTkLabel(
            self.preview_frame,
            text="🖍️ Clic para adjuntar boceto con crayón, imagen o blueprint\n(Soporta PNG, JPG, WEBP — Opcional si describes la pieza arriba)",
            font=("Segoe UI", 11, "italic"),
            text_color="#718093",
            justify="center"
        )
        self.lbl_preview.pack(expand=True)

        self.preview_frame.bind("<Button-1>", lambda e: self.select_image())
        self.lbl_preview.bind("<Button-1>", lambda e: self.select_image())

        # Quick Sketch Bar (Path input + From Chat + Paste Clipboard + Clear)
        quick_bar = ctk.CTkFrame(form_f, fg_color="transparent")
        quick_bar.pack(fill="x", pady=(0, 10))

        self.ent_img_path = ctk.CTkEntry(
            quick_bar,
            placeholder_text="Ruta opcional de boceto/imagen...",
            height=28,
            font=("Segoe UI", 10)
        )
        self.ent_img_path.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.ent_img_path.bind("<Return>", lambda e: self.load_image_from_path(self.ent_img_path.get().strip()))
        self.ent_img_path.bind("<FocusOut>", lambda e: self.load_image_from_path(self.ent_img_path.get().strip(), silent=True))

        has_chat_img = bool(
            (getattr(self.parent, "attached_image_path", None) and os.path.exists(self.parent.attached_image_path))
            or (getattr(self.parent, "last_image_path", None) and os.path.exists(self.parent.last_image_path))
        )
        self.btn_from_chat = ctk.CTkButton(
            quick_bar,
            text="📎 Del Chat",
            font=("Segoe UI", 10, "bold"),
            width=78,
            height=28,
            fg_color="#00a8ff" if has_chat_img else "#1c2541",
            hover_color="#00c0ff",
            text_color="#ffffff",
            command=self.use_chat_sketch
        )
        self.btn_from_chat.pack(side="left", padx=2)

        self.btn_paste_clip = ctk.CTkButton(
            quick_bar,
            text="📋 Pegar",
            font=("Segoe UI", 10, "bold"),
            width=66,
            height=28,
            fg_color="#1c2541",
            hover_color="#3a0ca3",
            text_color="#ffffff",
            command=self.paste_sketch_from_clipboard
        )
        self.btn_paste_clip.pack(side="left", padx=(2, 0))

        # 4. Create CAD Model Button (Tripo twin style)
        self.btn_create = ctk.CTkButton(
            form_f,
            text="Crear Modelo CAD",
            font=("Segoe UI", 13, "bold"),
            fg_color="#00ffcc",
            hover_color="#00b894",
            text_color="#03071e",
            height=38,
            command=self.start_generation
        )
        self.btn_create.pack(fill="x", pady=(4, 10))

        # 5. Status & Progress Bar
        self.status_lbl = ctk.CTkLabel(
            form_f,
            text="Estado: Listo",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2",
            wraplength=390,
            justify="left"
        )
        self.status_lbl.pack(anchor="w", pady=(2, 3))

        self.progress_bar = ctk.CTkProgressBar(form_f, progress_color="#00ffcc", fg_color="#1c2541")
        self.progress_bar.set(0)
        self.progress_bar.pack(fill="x", pady=(0, 6))

        # ==========================================
        # RIGHT PANEL (Blueprint Preview + Generated CAD Models)
        # ==========================================
        right_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541")
        right_f.grid(row=0, column=1, sticky="nsew", padx=15, pady=15)
        right_f.grid_columnconfigure(0, weight=1)
        right_f.grid_rowconfigure(0, weight=0)  # Header
        right_f.grid_rowconfigure(1, weight=0)  # Blueprint preview card
        right_f.grid_rowconfigure(2, weight=1)  # Scroll list
        right_f.grid_rowconfigure(3, weight=0)  # Folder button
        right_f.pack_propagate(False)

        ctk.CTkLabel(
            right_f,
            text="MODELOS CAD GENERADOS",
            font=("Segoe UI", 16, "bold"),
            text_color="#00ffcc"
        ).grid(row=0, column=0, sticky="w", padx=20, pady=(18, 8))

        # Interactive 3D Preview Viewport + Fullscreen Button (replaces static sketch/blueprint up top)
        self.viewer_3d = Interactive3DPreview(
            right_f,
            height=215,
            show_fullscreen_btn=True,
            fullscreen_parent=self
        )
        self.viewer_3d.grid(row=1, column=0, sticky="ew", padx=15, pady=(0, 10))

        # Scrollable list of CAD parts
        self.scroll_models = ctk.CTkScrollableFrame(right_f, fg_color="#03071e", border_width=1, border_color="#1c2541")
        self.scroll_models.grid(row=2, column=0, sticky="nsew", padx=15, pady=(0, 12))
        self.scroll_models.grid_columnconfigure(0, weight=1)

        self.btn_open_folder = ctk.CTkButton(
            right_f,
            text="📁 Abrir Carpeta de Modelos",
            font=("Segoe UI", 11, "bold"),
            fg_color="#1c2541",
            hover_color="#3a0ca3",
            text_color="#ffffff",
            height=30,
            command=self.open_models_directory
        )
        self.btn_open_folder.grid(row=3, column=0, sticky="ew", padx=15, pady=(0, 15))

        # Auto-preload sketch only if attached in the active chat turn or draft
        active_sketch = getattr(self.parent, "attached_image_path", None) or getattr(self.parent, "_turn_image_path", None)
        if active_sketch and os.path.exists(active_sketch):
            self.load_image_from_path(active_sketch, silent=True)

        self.refresh_models_list()

    def load_image_from_path(self, path: str, silent: bool = False):
        clean_p = str(path or "").strip().strip('"')
        if not clean_p:
            self.image_path = None
            return False
        if not os.path.exists(clean_p):
            if not silent:
                messagebox.showerror("Archivo no encontrado", f"No existe la imagen en:\n{clean_p}")
            return False
        self.image_path = clean_p
        self.ent_img_path.delete(0, "end")
        self.ent_img_path.insert(0, clean_p)
        try:
            pil_img = Image.open(clean_p)
            pil_img.thumbnail((230, 125))
            self.photo = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=pil_img.size)
            self.lbl_preview.configure(image=self.photo, text="")
        except Exception:
            self.lbl_preview.configure(image=None, text=f"📎 {os.path.basename(clean_p)}")
        return True

    def select_image(self):
        if self.generating:
            return
        path = filedialog.askopenfilename(
            title="Seleccionar Boceto, Dibujo a Crayón, Imagen o Blueprint",
            filetypes=[("Archivos de Imagen", "*.png *.jpg *.jpeg *.webp *.bmp")]
        )
        if path:
            self.load_image_from_path(path)

    def use_chat_sketch(self):
        if self.generating:
            return
        candidate = (
            getattr(self.parent, "attached_image_path", None)
            or getattr(self.parent, "last_image_path", None)
        )
        if candidate and os.path.exists(candidate):
            self.load_image_from_path(candidate)
            self.update_status(f"Boceto cargado desde el chat: {os.path.basename(candidate)}", 0.0)
        else:
            self.update_status("No hay imagen adjunta reciente en el chat.", 0.0)

    def paste_sketch_from_clipboard(self):
        if self.generating:
            return
        try:
            from PIL import ImageGrab
            clip = ImageGrab.grabclipboard()
            if isinstance(clip, Image.Image):
                os.makedirs(self.parent.images_dir, exist_ok=True)
                save_p = os.path.join(self.parent.images_dir, f"boceto_clip_{time.strftime('%Y%m%d_%H%M%S')}.png")
                clip.save(save_p)
                self.load_image_from_path(save_p)
                self.update_status("Boceto pegado desde el portapapeles.", 0.0)
            elif isinstance(clip, list) and clip and os.path.exists(str(clip[0])):
                self.load_image_from_path(str(clip[0]))
            else:
                self.update_status("El portapapeles no contiene una imagen.", 0.0)
        except Exception as ex:
            self.update_status(f"No se pudo leer el portapapeles: {ex}", 0.0)

    def select_and_preview_cad_model(self, step_path: str):
        if not step_path or not os.path.exists(step_path):
            return
        self.selected_step_path = step_path
        for sp, card_w in self._cad_card_refs:
            try:
                if card_w.winfo_exists():
                    card_w.configure(border_color="#00e5ff" if sp == step_path else "#1c2541")
            except Exception:
                pass
        base_no_ext = os.path.splitext(step_path)[0]
        mesh_file = f"{base_no_ext}.glb" if os.path.exists(f"{base_no_ext}.glb") else f"{base_no_ext}.stl"
        if os.path.exists(mesh_file):
            self.viewer_3d.load_model(mesh_file, up_axis="Z")

    def open_models_directory(self):
        try:
            os.startfile(self.models_dir)
        except Exception as e:
            messagebox.showerror("Error", f"No se pudo abrir el directorio de modelos: {e}")

    def open_model_file(self, filepath):
        try:
            if filepath and os.path.exists(filepath):
                os.startfile(filepath)
        except Exception as e:
            messagebox.showerror("Error", f"No se pudo abrir el archivo CAD: {e}")

    def refresh_models_list(self):
        for w in self.scroll_models.winfo_children():
            w.destroy()
        self._cad_card_refs = []

        import glob
        # Discover per-model subfolders inside models/ (e.g. models/soporte de celular/*.step) + legacy cad_models
        candidates = (
            glob.glob(os.path.join(self.models_dir, "*", "*.step"))
            + glob.glob(os.path.join(self.models_dir, "*.step"))
            + (glob.glob(os.path.join(self.legacy_cad_dir, "*", "*.step")) if os.path.exists(self.legacy_cad_dir) else [])
            + (glob.glob(os.path.join(self.legacy_cad_dir, "*.step")) if os.path.exists(self.legacy_cad_dir) else [])
        )
        step_files = list({os.path.normcase(os.path.abspath(p)): p for p in candidates}.values())
        step_files.sort(key=os.path.getmtime, reverse=True)

        if not step_files:
            ctk.CTkLabel(
                self.scroll_models,
                text="No hay modelos CAD generados aún.\nAdjunta un boceto o escribe las medidas y pulsa 'Crear Modelo CAD'.",
                font=("Segoe UI", 11, "italic"),
                text_color="#718093",
                justify="center"
            ).pack(pady=35)
            return

        # Auto-select and show 3D preview of newest model if none selected yet
        if self.selected_step_path is None or not os.path.exists(self.selected_step_path):
            self.selected_step_path = step_files[0]
            self.after(50, lambda sp=step_files[0]: self.select_and_preview_cad_model(sp))

        for step_path in step_files:
            base_no_ext = os.path.splitext(step_path)[0]
            parent_folder = os.path.dirname(step_path)
            is_subfolder = os.path.abspath(parent_folder) not in (
                os.path.abspath(self.models_dir),
                os.path.abspath(self.legacy_cad_dir),
            )
            part_title = os.path.basename(parent_folder) if is_subfolder else os.path.basename(base_no_ext)
            stl_p = f"{base_no_ext}.stl"
            bp_p = f"{base_no_ext}_blueprint.png"
            is_sel = (step_path == self.selected_step_path)

            size_kb = os.path.getsize(step_path) / 1024.0
            mtime_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(step_path)))

            card = ctk.CTkFrame(
                self.scroll_models,
                fg_color="#0b132b",
                border_width=1,
                border_color="#00e5ff" if is_sel else "#1c2541",
                height=56,
                cursor="hand2"
            )
            card.pack(fill="x", pady=4, padx=5)
            card.pack_propagate(False)
            self._cad_card_refs.append((step_path, card))

            info_f = ctk.CTkFrame(card, fg_color="transparent", cursor="hand2")
            info_f.pack(side="left", fill="both", expand=True, padx=10, pady=5)

            lbl_n = ctk.CTkLabel(info_f, text=part_title, font=("Segoe UI", 12, "bold"), text_color="#ffffff", cursor="hand2")
            lbl_n.pack(anchor="w")

            lbl_meta = ctk.CTkLabel(info_f, text=f"{mtime_str} | STEP {size_kb:.0f} KB", font=("Consolas", 9), text_color="#718093", cursor="hand2")
            lbl_meta.pack(anchor="w")

            # Clicking anywhere on the model card previews its 3D model up top!
            for clickable in (card, info_f, lbl_n, lbl_meta):
                clickable.bind("<Button-1>", lambda e, sp=step_path: self.select_and_preview_cad_model(sp))

            btns_f = ctk.CTkFrame(card, fg_color="transparent")
            btns_f.pack(side="right", padx=6, pady=12)

            if is_subfolder:
                ctk.CTkButton(
                    btns_f, text="📁", font=("Segoe UI", 10),
                    fg_color="#1c2541", hover_color="#3a0ca3", text_color="#ffffff",
                    width=28, height=24,
                    command=lambda d=parent_folder: self.open_model_file(d)
                ).pack(side="left", padx=2)

            if os.path.exists(bp_p):
                ctk.CTkButton(
                    btns_f, text="Plano", font=("Segoe UI", 10, "bold"),
                    fg_color="#1c2541", hover_color="#00a8ff", text_color="#00e5ff",
                    width=44, height=24,
                    command=lambda p=bp_p: self.open_model_file(p)
                ).pack(side="left", padx=2)

            ctk.CTkButton(
                btns_f, text="STEP", font=("Segoe UI", 10, "bold"),
                fg_color="#00e5ff", hover_color="#00a8ff", text_color="#03071e",
                width=44, height=24,
                command=lambda p=step_path: self.open_model_file(p)
            ).pack(side="left", padx=2)

            if os.path.exists(stl_p):
                ctk.CTkButton(
                    btns_f, text="STL", font=("Segoe UI", 10, "bold"),
                    fg_color="#ffb300", hover_color="#ffa000", text_color="#03071e",
                    width=40, height=24,
                    command=lambda p=stl_p: self.open_model_file(p)
                ).pack(side="left", padx=2)

    def start_generation(self):
        if self.generating:
            return

        proj_name = self.ent_name.get().strip()
        specs_txt = self.ent_specs.get().strip()
        typed_path = self.ent_img_path.get().strip()

        if typed_path and typed_path != (self.image_path or ""):
            self.load_image_from_path(typed_path, silent=True)

        if not proj_name:
            proj_name = f"pieza_cad_{time.strftime('%H%M%S')}"
            self.ent_name.insert(0, proj_name)

        if not specs_txt and not self.image_path:
            self.update_status("⚠️ Adjunta un boceto/imagen o escribe las especificaciones de la pieza.", 0.0)
            return

        self.generating = True
        self.btn_create.configure(state="disabled", text="PROCESANDO CAD...")
        self.update_status("Iniciando motor CAD paramétrico...", 0.08)

        threading.Thread(
            target=self.generation_worker,
            args=(proj_name, specs_txt, self.image_path),
            daemon=True
        ).start()

    def generation_worker(self, proj_name, specs_txt, sketch_path):
        try:
            engine = CADGeneratorEngine(config=self.parent.config, cad_dir=self.models_dir)
            info = engine.generate_cad(
                description=specs_txt or f"Modelo CAD mecánico funcional '{proj_name}' basado en el boceto adjunto.",
                sketch_image_path=sketch_path,
                model_name=proj_name,
                status_callback=self.update_status,
            )

            dims = info["dimensions_mm"]
            done_msg = (
                f"✅ ¡Listo! '{info['name']}' ({dims['width_x']}×{dims['depth_y']}×{dims['height_z']} mm) — "
                f"Guardado en models/{info['name']}/"
            )

            def _on_ui_success():
                self.status_lbl.configure(text=f"Estado: {done_msg}", text_color="#2ed573")
                self.progress_bar.set(1.0)
                self.selected_step_path = info.get("step_path")
                self.refresh_models_list()
                if info.get("step_path"):
                    self.select_and_preview_cad_model(info["step_path"])
                self.parent.notify_task_completion(
                    "✅ Image to model (CAD) — Pieza Lista",
                    f"Carpeta 'models/{info['name']}/' creada ({dims['width_x']}×{dims['depth_y']}×{dims['height_z']} mm).",
                    level="success"
                )

            self.after(0, _on_ui_success)

        except Exception as e:
            logger.error(f"CAD generation error: {e}")
            err_short = str(e)
            if len(err_short) > 130:
                err_short = err_short[:127] + "..."
            self.after(0, lambda msg=err_short: self.status_lbl.configure(text=f"Estado: ❌ Error — {msg}", text_color="#ff4757"))
            self.after(0, lambda: self.progress_bar.set(0.0))
        finally:
            self.generating = False
            self.after(0, lambda: self.btn_create.configure(state="normal", text="Crear Modelo CAD"))

    def update_status(self, text, progress_val):
        def _upd():
            if self.winfo_exists():
                self.status_lbl.configure(text=f"Estado: {text}", text_color="#a5b1c2")
                self.progress_bar.set(progress_val)
        self.after(0, _upd)


class DomoticaWindow(ctk.CTkToplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Domótica (Home Assistant)")
        self.geometry("950x650")
        self.resizable(True, True)
        
        # Ensure it appears on top
        self.transient(parent)
        self.grab_set()
        
        # State
        self.connecting = False
        self.entities = []
        
        # Layout
        self.grid_rowconfigure(0, weight=0) # Top Panel (credentials)
        self.grid_rowconfigure(1, weight=1) # Main Scrollable content
        self.grid_columnconfigure(0, weight=1)
        
        # TOP PANEL: Credentials & Status
        top_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541", height=80)
        top_f.grid(row=0, column=0, sticky="ew", padx=15, pady=15)
        top_f.grid_propagate(False)
        
        # URL Label & Entry
        lbl_url = ctk.CTkLabel(top_f, text="HA URL:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2")
        lbl_url.pack(side="left", padx=(15, 5), pady=25)
        
        self.ent_url = ctk.CTkEntry(top_f, placeholder_text="http://192.168.1.X:8123", width=200)
        self.ent_url.pack(side="left", padx=5, pady=25)
        self.ent_url.insert(0, self.parent.config.get("homeassistant_url", "http://localhost:8123"))
        
        # Token Label & Entry
        lbl_tok = ctk.CTkLabel(top_f, text="Token:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2")
        lbl_tok.pack(side="left", padx=(15, 5), pady=25)
        
        self.ent_token = ctk.CTkEntry(top_f, placeholder_text="Acceso de Larga Duración...", show="*", width=220)
        self.ent_token.pack(side="left", padx=5, pady=25)
        self.ent_token.insert(0, self.parent.config.get("homeassistant_token", ""))
        
        # Connect Button
        self.btn_connect = ctk.CTkButton(
            top_f, text="Conectar y Guardar", font=("Segoe UI", 11, "bold"),
            fg_color="#00ffcc", hover_color="#00b894", text_color="#03071e",
            width=130, command=self.save_and_connect
        )
        self.btn_connect.pack(side="left", padx=15, pady=25)
        
        # Status Light Indicator
        self.status_indicator = ctk.CTkLabel(top_f, text="● Desconectado", font=("Segoe UI", 11, "bold"), text_color="#ff4757")
        self.status_indicator.pack(side="left", padx=10, pady=25)
        
        # Refresh Button
        self.btn_refresh = ctk.CTkButton(
            top_f, text="🔄 Refrescar", font=("Segoe UI", 11, "bold"),
            fg_color="#1c2541", hover_color="#3a0ca3", text_color="#ffffff",
            width=90, command=self.fetch_devices_async
        )
        self.btn_refresh.pack(side="right", padx=15, pady=25)
        
        # MAIN SCROLLABLE CONTENT: Scrollable frame to show cards
        self.scroll_devices = ctk.CTkScrollableFrame(self, fg_color="#03071e", border_width=1, border_color="#1c2541")
        self.scroll_devices.grid(row=1, column=0, sticky="nsew", padx=15, pady=(0, 15))
        self.scroll_devices.grid_columnconfigure(0, weight=1)
        self.scroll_devices.grid_columnconfigure(1, weight=1) # 2 columns grid for cards
        
        # If credentials exist, try connecting initially
        if self.parent.config.get("homeassistant_token"):
            self.fetch_devices_async()
            
    def save_and_connect(self):
        url = self.ent_url.get().strip()
        token = self.ent_token.get().strip()
        
        if not url:
            messagebox.showerror("Error", "Por favor ingrese la URL de Home Assistant.")
            return
        if not token:
            messagebox.showerror("Error", "Por favor ingrese su Token de Acceso.")
            return
            
        # Remove trailing slash from URL
        if url.endswith("/"):
            url = url[:-1]
            
        self.parent.config["homeassistant_url"] = url
        self.parent.config["homeassistant_token"] = token
        save_config(self.parent.config)
        
        self.fetch_devices_async()
        
    def fetch_devices_async(self):
        if self.connecting:
            return
        self.connecting = True
        self.btn_refresh.configure(state="disabled", text="Cargando...")
        self.status_indicator.configure(text="● Consultando API...", text_color="#eccc68")
        
        threading.Thread(target=self.fetch_devices_worker, daemon=True).start()
        
    def fetch_devices_worker(self):
        url = self.parent.config.get("homeassistant_url", "")
        token = self.parent.config.get("homeassistant_token", "")
        
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }
        
        try:
            # First, check API connection status
            test_resp = requests.get(f"{url}/api/", headers=headers, timeout=10)
            if test_resp.status_code != 200:
                raise Exception(f"Código de estado HTTP: {test_resp.status_code}")
                
            # Fetch all states
            states_resp = requests.get(f"{url}/api/states", headers=headers, timeout=15)
            if states_resp.status_code != 200:
                raise Exception(f"Error al obtener estados: HTTP {states_resp.status_code}")
                
            entities_data = states_resp.json()
            
            # Filter entities we can show and control
            allowed_domains = ("light", "switch", "input_boolean", "sensor", "binary_sensor", "climate")
            filtered_entities = []
            
            for ent in entities_data:
                ent_id = ent.get("entity_id", "")
                domain = ent_id.split(".")[0] if "." in ent_id else ""
                if domain in allowed_domains:
                    filtered_entities.append(ent)
                    
            # Sort by friendly name
            filtered_entities.sort(key=lambda e: e.get("attributes", {}).get("friendly_name") or e.get("entity_id"))
            
            self.entities = filtered_entities
            self.after(0, lambda: self.status_indicator.configure(text="● Conectado", text_color="#2ed573"))
            self.after(0, self.render_entities)
            
        except Exception as e:
            self.entities = []
            self.after(0, lambda: self.status_indicator.configure(text="● Error", text_color="#ff4757"))
            self.after(0, lambda err=str(e): messagebox.showerror("Error de Conexión", f"No se pudo establecer conexión con Home Assistant:\n{err}"))
            self.after(0, self.render_entities)
            
        finally:
            self.connecting = False
            self.after(0, lambda: self.btn_refresh.configure(state="normal", text="🔄 Refrescar"))
            
    def render_entities(self):
        # Clear main area
        for w in self.scroll_devices.winfo_children():
            w.destroy()
            
        if not self.entities:
            lbl_empty = ctk.CTkLabel(
                self.scroll_devices,
                text="No hay dispositivos compatibles listados o no se pudo conectar.\nVerifique sus credenciales de Home Assistant.",
                font=("Segoe UI", 12, "italic"),
                text_color="#718093"
            )
            lbl_empty.pack(pady=60)
            return
            
        # Draw 2 columns layout
        for i, ent in enumerate(self.entities):
            ent_id = ent.get("entity_id", "")
            domain = ent_id.split(".")[0]
            state = ent.get("state", "unknown")
            attrs = ent.get("attributes", {})
            friendly_name = attrs.get("friendly_name") or ent_id
            
            # Map Emojis
            emoji = "⚙️"
            if domain == "light":
                emoji = "💡"
            elif domain in ("switch", "input_boolean"):
                emoji = "🔌"
            elif domain == "sensor":
                emoji = "🌡️"
            elif domain == "binary_sensor":
                emoji = "🚪"
            elif domain == "climate":
                emoji = "❄️" if state == "cool" else "🔥" if state == "heat" else "🍃"
                
            unit = attrs.get("unit_of_measurement", "")
            state_text = f"{state} {unit}".strip()
            
            # Card Container
            card = ctk.CTkFrame(self.scroll_devices, fg_color="#0b132b", border_width=1, border_color="#1c2541", height=75)
            # Grid layout for cards in 2 columns
            r = i // 2
            c = i % 2
            card.grid(row=r, column=c, sticky="nsew", padx=10, pady=8)
            card.grid_propagate(False)
            
            # Grid internally for card: 3 columns (Icon/Name, State, Control)
            card.columnconfigure(0, weight=2)
            card.columnconfigure(1, weight=1)
            card.columnconfigure(2, weight=1)
            card.rowconfigure(0, weight=1)
            
            # Icon + Name
            info_f = ctk.CTkFrame(card, fg_color="transparent")
            info_f.grid(row=0, column=0, sticky="w", padx=10, pady=10)
            
            lbl_emoji_name = ctk.CTkLabel(
                info_f, 
                text=f"{emoji} {friendly_name}", 
                font=("Segoe UI", 12, "bold"), 
                text_color="#ffffff",
                anchor="w",
                justify="left"
            )
            lbl_emoji_name.pack(anchor="w")
            
            lbl_ent_id = ctk.CTkLabel(info_f, text=ent_id, font=("Consolas", 9), text_color="#718093", anchor="w")
            lbl_ent_id.pack(anchor="w")
            
            # State label
            lbl_state = ctk.CTkLabel(
                card, 
                text=state_text.upper(), 
                font=("Segoe UI", 11, "bold"), 
                text_color="#00ffcc" if state in ("on", "open", "active") or domain == "sensor" else "#a5b1c2"
            )
            lbl_state.grid(row=0, column=1, sticky="center", padx=5)
            
            # Controls
            control_f = ctk.CTkFrame(card, fg_color="transparent")
            control_f.grid(row=0, column=2, sticky="e", padx=10)
            
            if domain in ("light", "switch", "input_boolean"):
                # Toggle Switch
                is_on = state == "on"
                
                # Switch command
                def make_toggle_cmd(eid=ent_id, cur_st=state, label=lbl_state):
                    return lambda val: self.toggle_entity(eid, cur_st, label)
                    
                switch_widget = ctk.CTkSwitch(
                    control_f, text="", width=40, height=20,
                    progress_color="#00ffcc", fg_color="#1c2541"
                )
                if is_on:
                    switch_widget.select()
                switch_widget.configure(command=make_toggle_cmd(ent_id, state, lbl_state))
                switch_widget.pack()
                
            elif domain == "climate":
                # Temperature target controls
                tgt_temp = attrs.get("temperature") or attrs.get("target_temp_high") or 22
                
                lbl_tgt = ctk.CTkLabel(control_f, text=f"{tgt_temp}°", font=("Segoe UI", 11, "bold"), text_color="#ffffff")
                
                def make_temp_cmd(eid=ent_id, cur_t=tgt_temp, diff=1, label=lbl_tgt):
                    return lambda: self.adjust_temperature(eid, cur_t, diff, label)
                    
                btn_down = ctk.CTkButton(
                    control_f, text="-", font=("Segoe UI", 11, "bold"),
                    fg_color="#1c2541", hover_color="#3a0ca3", text_color="#ffffff",
                    width=22, height=22, command=make_temp_cmd(ent_id, tgt_temp, -1, lbl_tgt)
                )
                btn_down.pack(side="left", padx=2)
                
                lbl_tgt.pack(side="left", padx=2)
                
                btn_up = ctk.CTkButton(
                    control_f, text="+", font=("Segoe UI", 11, "bold"),
                    fg_color="#1c2541", hover_color="#3a0ca3", text_color="#ffffff",
                    width=22, height=22, command=make_temp_cmd(ent_id, tgt_temp, 1, lbl_tgt)
                )
                btn_up.pack(side="left", padx=2)
                
            else:
                # Sensors and binary sensors don't have control widgets, just display a check icon or state info
                lbl_no_ctrl = ctk.CTkLabel(control_f, text="Lectura", font=("Segoe UI", 9, "italic"), text_color="#718093")
                lbl_no_ctrl.pack()
                
    def toggle_entity(self, entity_id, current_state, label_to_update):
        domain = entity_id.split(".")[0]
        service = "turn_off" if current_state == "on" else "turn_on"
        
        # UI optimistic update
        new_state = "off" if current_state == "on" else "on"
        label_to_update.configure(
            text=new_state.upper(),
            text_color="#a5b1c2" if new_state == "off" else "#00ffcc"
        )
        
        threading.Thread(
            target=self.call_service_worker,
            args=(domain, service, {"entity_id": entity_id}),
            daemon=True
        ).start()
        
    def adjust_temperature(self, entity_id, current_temp, difference, label_to_update):
        new_temp = float(current_temp) + difference
        label_to_update.configure(text=f"{new_temp}°")
        
        threading.Thread(
            target=self.call_service_worker,
            args=("climate", "set_temperature", {"entity_id": entity_id, "temperature": new_temp}),
            daemon=True
        ).start()
        
    def call_service_worker(self, domain, service, service_data):
        url = self.parent.config.get("homeassistant_url", "")
        token = self.parent.config.get("homeassistant_token", "")
        
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }
        
        try:
            resp = requests.post(
                f"{url}/api/services/{domain}/{service}",
                headers=headers,
                json=service_data,
                timeout=10
            )
            if resp.status_code not in (200, 201):
                logger.error(f"Error calling service: HTTP {resp.status_code} - {resp.text}")
                
            # Trigger list update after a short delay to get the new state correctly from HA
            time.sleep(1)
            self.after(0, self.fetch_devices_async)
        except Exception as e:
            logger.error(f"Failed to trigger service call: {e}")


class SatellitesWindow(ctk.CTkToplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Red de Satélites Stark")
        self.geometry("950x650")
        self.minsize(540, 420)
        self.resizable(True, True)
        
        self.transient(parent)
        self.grab_set()
        
        # State
        self.active = True
        self.selected_satellite = "STARK-I (Veronica)"
        self.sat_angle = 0.0
        
        # Satellite Data Simulator
        self.satellites_db = {
            "STARK-I (Veronica)": {"status": "EN ÓRBITA", "signal": 98, "type": "GEOSÍNCRONA", "lat": 12.45, "lon": -45.67, "alt": 35786},
            "STARK-II (Defensa)": {"status": "STANDBY", "signal": 84, "type": "POLAR BAJA", "lat": -82.11, "lon": 120.34, "alt": 850},
            "STARK-III (Láser Orbital)": {"status": "DIAGNÓSTICO", "signal": 42, "type": "HELIOSÍNCRONA", "lat": 45.12, "lon": 12.98, "alt": 1200},
            "STARK-IV (Comunicación)": {"status": "ACTIVO", "signal": 99, "type": "ÓRBITA ELÍPTICA", "lat": 5.76, "lon": -118.45, "alt": 20200}
        }
        
        # Layout: 2 Columns (Sidebar list vs main view)
        self.grid_columnconfigure(0, weight=0, minsize=260)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        
        # LEFT BAR (Satellite Selection)
        left_f = ctk.CTkFrame(self, fg_color="#081c15", border_width=1, border_color="#52b788")
        left_f.grid(row=0, column=0, sticky="nsew", padx=15, pady=15)
        left_f.pack_propagate(False)
        
        lbl_l_title = ctk.CTkLabel(left_f, text="RED STARK S.O.D.", font=("Segoe UI", 16, "bold"), text_color="#52b788")
        lbl_l_title.pack(anchor="w", padx=20, pady=(20, 10))
        
        self.scroll_sats = ctk.CTkScrollableFrame(left_f, fg_color="transparent")
        self.scroll_sats.pack(fill="both", expand=True, padx=10, pady=10)
        
        # Render satellite buttons
        self.sat_buttons = {}
        self.render_satellite_buttons()
        
        # RIGHT BAR (Radar Grid & Logs)
        right_f = ctk.CTkFrame(self, fg_color="#020907", border_width=1, border_color="#52b788")
        right_f.grid(row=0, column=1, sticky="nsew", padx=15, pady=15)
        right_f.grid_columnconfigure(0, weight=1)
        right_f.grid_rowconfigure(0, weight=1) # Radar canvas
        right_f.grid_rowconfigure(1, weight=0, minsize=180) # Console logs
        right_f.pack_propagate(False)
        
        # Radar Canvas
        self.canvas_radar = ctk.CTkCanvas(right_f, bg="#020907", highlightthickness=1, highlightbackground="#1b4332")
        self.canvas_radar.grid(row=0, column=0, sticky="nsew", padx=15, pady=15)
        
        # Console Log Panel
        log_f = ctk.CTkFrame(right_f, fg_color="#051c12", border_width=1, border_color="#1b4332")
        log_f.grid(row=1, column=0, sticky="nsew", padx=15, pady=(0, 15))
        log_f.grid_columnconfigure(0, weight=1)
        log_f.grid_rowconfigure(0, weight=1)
        
        self.txt_logs = ctk.CTkTextbox(log_f, font=("Consolas", 10), text_color="#74c69d", fg_color="transparent")
        self.txt_logs.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)
        self.txt_logs.configure(state="disabled")
        
        # Log Init
        self.log_message("Conectando terminal satelital Stark Link...")
        self.log_message("Enlace descendente establecido exitosamente.")
        
        # Start Radar animation & Log simulation
        self.animate_radar()
        threading.Thread(target=self.live_telemetry_worker, daemon=True).start()
        
    def render_satellite_buttons(self):
        for widget in self.scroll_sats.winfo_children():
            widget.destroy()
            
        for name, data in self.satellites_db.items():
            is_sel = name == self.selected_satellite
            bg_card = "#1b4332" if is_sel else "#0b251a"
            border_c = "#52b788" if is_sel else "#1b4332"
            
            card = ctk.CTkFrame(self.scroll_sats, fg_color=bg_card, border_width=1, border_color=border_c, height=65)
            card.pack(fill="x", pady=5)
            card.pack_propagate(False)
            
            # Click trigger
            def make_select(n=name):
                return lambda e: self.select_sat(n)
            card.bind("<Button-1>", make_select(name))
            
            # Labels
            lbl_name = ctk.CTkLabel(card, text=name, font=("Segoe UI", 11, "bold"), text_color="#ffffff")
            lbl_name.pack(anchor="w", padx=10, pady=(6, 2))
            lbl_name.bind("<Button-1>", make_select(name))
            
            lbl_st = ctk.CTkLabel(card, text=f"{data['status']} | Señal: {data['signal']}%", font=("Consolas", 9), text_color="#74c69d" if data['signal'] > 50 else "#ff4757")
            lbl_st.pack(anchor="w", padx=10)
            lbl_st.bind("<Button-1>", make_select(name))
            
    def select_sat(self, name):
        self.selected_satellite = name
        self.render_satellite_buttons()
        self.log_message(f"Enlace de comunicación redirigido a {name} ({self.satellites_db[name]['type']})")
        
    def log_message(self, text):
        import time
        date_str = time.strftime("%H:%M:%S")
        log_line = f"[{date_str}] STARK-NET: {text}\n"
        self.txt_logs.configure(state="normal")
        self.txt_logs.insert("end", log_line)
        self.txt_logs.see("end")
        self.txt_logs.configure(state="disabled")
        
    def animate_radar(self):
        if not self.active or not self.winfo_exists():
            return
            
        try:
            self.canvas_radar.delete("all")
            w = self.canvas_radar.winfo_width()
            h = self.canvas_radar.winfo_height()
            
            if w <= 1 or h <= 1:
                self.after(100, self.animate_radar)
                return
                
            cx = w / 2
            cy = h / 2
            r_max = min(w, h) / 2.2
            
            # Draw radar circles
            for i in range(1, 5):
                r = r_max * (i / 4.0)
                self.canvas_radar.create_oval(cx - r, cy - r, cx + r, cy + r, outline="#1b4332", width=1)
                
            # Draw radar lines
            self.canvas_radar.create_line(cx - r_max, cy, cx + r_max, cy, fill="#1b4332", width=1)
            self.canvas_radar.create_line(cx, cy - r_max, cx, cy + r_max, fill="#1b4332", width=1)
            
            # Draw radar sweep line
            import math
            self.sat_angle = (self.sat_angle + 0.02) % (2 * math.pi)
            sx = cx + r_max * math.cos(self.sat_angle)
            sy = cy + r_max * math.sin(self.sat_angle)
            self.canvas_radar.create_line(cx, cy, sx, sy, fill="#40916c", width=2)
            
            # Draw Satellite dot moving along a path (circle orbit)
            sat_data = self.satellites_db[self.selected_satellite]
            orb_r = r_max * 0.7
            # Determine angle offset based on satellite details
            offset = 1.0 if "Veronica" in self.selected_satellite else 2.5 if "Defensa" in self.selected_satellite else 4.0 if "Láser" in self.selected_satellite else 5.5
            sat_ang = (self.sat_angle * 0.5 + offset) % (2 * math.pi)
            px = cx + orb_r * math.cos(sat_ang)
            py = cy + orb_r * math.sin(sat_ang)
            
            # Draw orbital path line
            self.canvas_radar.create_oval(cx - orb_r, cy - orb_r, cx + orb_r, cy + orb_r, outline="#1b4332", width=1, dash=(3, 5))
            
            # Draw pulsing dot
            pulse = math.sin(self.sat_angle * 10) * 3 + 6
            self.canvas_radar.create_oval(px - pulse, py - pulse, px + pulse, py + pulse, fill="#52b788", outline="#74c69d", width=1)
            self.canvas_radar.create_text(px + pulse + 5, py, text=self.selected_satellite.split()[0], fill="#ffffff", font=("Segoe UI", 8, "bold"), anchor="w")
            
            # Telemetry text overlay in radar canvas
            self.canvas_radar.create_text(
                15, 15,
                text=f"SATÉLITE: {self.selected_satellite.upper()}\n"
                     f"ESTADO: {sat_data['status']}\n"
                     f"ALTITUD: {sat_data['alt']:,} KM\n"
                     f"LATITUD: {sat_data['lat']:.4f}°\n"
                     f"LONGITUD: {sat_data['lon']:.4f}°",
                fill="#74c69d", font=("Consolas", 10), anchor="nw"
            )
            
        except Exception:
            pass
            
        self.after(50, self.animate_radar)
        
    def live_telemetry_worker(self):
        import random
        while self.active:
            time.sleep(random.randint(3, 6))
            if not self.winfo_exists():
                break
                
            # Randomly fluctuate lat/lon coordinates
            sat_data = self.satellites_db[self.selected_satellite]
            sat_data["lat"] = max(-90.0, min(90.0, sat_data["lat"] + random.uniform(-0.02, 0.02)))
            sat_data["lon"] = (sat_data["lon"] + random.uniform(-0.05, 0.05) + 180) % 360 - 180
            
            # Random log entries
            logs = [
                f"Corrección de vector orbital ejecutada. Delta-V: +{random.uniform(0.01, 0.05):.3f} m/s.",
                f"Ping de latencia de enlace descendente: {random.randint(120, 350)} ms.",
                "Estructura térmica estable dentro del rango de operación.",
                f"Carga de baterías solares: {random.randint(92, 100)}%.",
                f"Intensidad de señal del transpondedor: {random.randint(80, 100)}%."
            ]
            self.log_message(random.choice(logs))
            
    def destroy(self):
        self.active = False
        super().destroy()


class AppConfigWindow(ctk.CTkToplevel):
    def __init__(self, parent, app_index):
        super().__init__(parent)
        self.parent = parent
        self.app_index = app_index
        
        self.title("Configuración de Aplicación")
        self.geometry("480x370")
        self.resizable(False, False)
        
        self.transient(parent)
        self.grab_set()
        
        # Get App details
        self.app = self.parent.config["apps"][self.app_index]
        self.app_name = self.app.get("name", "")
        self.app_path = self.app.get("path", "")
        self.app_type = self.app.get("type", "Programa externo")
        self.app_id = self.app.get("id") # None for non-native
        
        # Layout
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        
        main_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541")
        main_f.grid(row=0, column=0, sticky="nsew", padx=15, pady=15)
        
        # Title
        lbl_title = ctk.CTkLabel(main_f, text=f"CONFIGURACIÓN: {self.app_name.upper()}", font=("Segoe UI", 13, "bold"), text_color="#00e5ff")
        lbl_title.pack(anchor="w", padx=20, pady=(15, 8))
        
        # Name Entry
        lbl_name = ctk.CTkLabel(main_f, text="Nombre de la Aplicación:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_name.pack(anchor="w", padx=20, pady=(3, 2))
        
        self.ent_name = ctk.CTkEntry(main_f, placeholder_text="Nombre...", width=400)
        self.ent_name.pack(anchor="w", padx=20, pady=(0, 6))
        self.ent_name.insert(0, self.app_name)

        # Type OptionMenu
        lbl_type = ctk.CTkLabel(main_f, text="Tipo de Aplicación:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_type.pack(anchor="w", padx=20, pady=(3, 2))
        
        self.opt_type = ctk.CTkOptionMenu(
            main_f,
            values=["API", "App nativo", "Programa externo", "Script"],
            width=250,
            fg_color="#1c2541",
            button_color="#00e5ff",
            button_hover_color="#00a8ff"
        )
        self.opt_type.pack(anchor="w", padx=20, pady=(0, 6))
        if self.app_type in self.opt_type._values:
            self.opt_type.set(self.app_type)
        else:
            self.opt_type.set("Programa externo")
        
        # Path Entry
        lbl_path = ctk.CTkLabel(main_f, text="Ruta o Ejecutable del Sistema / Script:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_path.pack(anchor="w", padx=20, pady=(3, 2))
        
        path_frame = ctk.CTkFrame(main_f, fg_color="transparent")
        path_frame.pack(fill="x", padx=20, pady=(0, 15))
        
        self.ent_path = ctk.CTkEntry(path_frame, placeholder_text="Ruta...", width=300)
        self.ent_path.pack(side="left")
        self.ent_path.insert(0, self.app_path)
        
        # Browse Button
        def browse_path():
            p = filedialog.askopenfilename(
                title="Seleccionar Ejecutable o Script",
                filetypes=[
                    ("Ejecutables y Scripts", "*.exe;*.py;*.pyw;*.bat;*.cmd;*.ps1"),
                    ("Scripts de Python (*.py, *.pyw)", "*.py;*.pyw"),
                    ("Archivos Batch (*.bat, *.cmd)", "*.bat;*.cmd"),
                    ("Scripts de PowerShell (*.ps1)", "*.ps1"),
                    ("Ejecutables (*.exe)", "*.exe"),
                    ("Todos los archivos", "*.*")
                ]
            )
            if p:
                self.ent_path.delete(0, "end")
                self.ent_path.insert(0, p)
                if p.lower().endswith(('.py', '.pyw', '.bat', '.cmd', '.ps1')):
                    self.opt_type.set("Script")
                
        btn_browse = ctk.CTkButton(
            path_frame, text="Examinar", font=("Segoe UI", 10),
            fg_color="#1c2541", hover_color="#3a0ca3", text_color="#ffffff",
            width=90, command=browse_path
        )
        btn_browse.pack(side="right")
        
        # Action Buttons Frame
        btn_frame = ctk.CTkFrame(main_f, fg_color="transparent")
        btn_frame.pack(fill="x", padx=20, pady=(5, 10))
        
        # Save Button
        btn_save = ctk.CTkButton(
            btn_frame, text="Guardar", font=("Segoe UI", 11, "bold"),
            fg_color="#2ed573", hover_color="#26af5f", text_color="#0a0f1d",
            width=120, command=self.save_changes
        )
        btn_save.pack(side="left", padx=(0, 5))
        
        # Cancel Button
        btn_cancel = ctk.CTkButton(
            btn_frame, text="Cancelar", font=("Segoe UI", 11, "bold"),
            fg_color="#718093", hover_color="#57606f", text_color="#ffffff",
            width=120, command=self.destroy
        )
        btn_cancel.pack(side="left", padx=5)
        
        # Delete Button
        btn_del = ctk.CTkButton(
            btn_frame, text="Eliminar", font=("Segoe UI", 11, "bold"),
            fg_color="#ff4757", hover_color="#ff6b81", text_color="#ffffff",
            width=120, command=self.delete_app
        )
        btn_del.pack(side="right")
        
    def save_changes(self):
        new_name = self.ent_name.get().strip()
        new_path = self.ent_path.get().strip()
        new_type = self.opt_type.get()
        
        if not new_name:
            messagebox.showerror("Error", "El nombre de la aplicación no puede estar vacío.")
            return
            
        apps = self.parent.config.get("apps", [])
        
        for i, app in enumerate(apps):
            if i != self.app_index and app.get("name", "").lower() == new_name.lower():
                messagebox.showerror("Error", f"Ya existe otra aplicación registrada con el nombre '{new_name}'.")
                return
                
        apps[self.app_index]["name"] = new_name
        apps[self.app_index]["path"] = new_path
        apps[self.app_index]["type"] = new_type
        
        self.parent.config["apps"] = apps
        save_config(self.parent.config)
        
        self.parent.refresh_apps_list()
        self.parent.init_ai_client()
        self.parent.console_log(f"Aplicación editada: {new_name} [{new_type}]")
        self.destroy()
        
    def delete_app(self):
        if self.app_id:
            messagebox.showerror("Error", f"La aplicación del sistema '{self.app_name}' no puede ser eliminada.")
            return
            
        if not messagebox.askyesno("Eliminar Aplicación", f"¿Desea eliminar la aplicación '{self.app_name}' de la consola?"):
            return
            
        apps = self.parent.config.get("apps", [])
        apps.pop(self.app_index)
        self.parent.config["apps"] = apps
        save_config(self.parent.config)
        
        self.parent.refresh_apps_list()
        self.parent.init_ai_client()
        self.parent.console_log(f"Aplicación eliminada: {self.app_name}")
        self.destroy()


class AddAppWindow(ctk.CTkToplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Registrar Nueva Aplicación")
        self.geometry("480x370")
        self.resizable(False, False)
        
        self.transient(parent)
        self.grab_set()
        
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        
        main_f = ctk.CTkFrame(self, fg_color="#0b132b", border_width=1, border_color="#1c2541")
        main_f.grid(row=0, column=0, sticky="nsew", padx=15, pady=15)
        
        lbl_title = ctk.CTkLabel(main_f, text="REGISTRAR NUEVA APLICACIÓN", font=("Segoe UI", 13, "bold"), text_color="#00e5ff")
        lbl_title.pack(anchor="w", padx=20, pady=(15, 8))
        
        lbl_name = ctk.CTkLabel(main_f, text="Nombre de la Aplicación:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_name.pack(anchor="w", padx=20, pady=(3, 2))
        
        self.ent_name = ctk.CTkEntry(main_f, placeholder_text="Ej. Spotify, VS Code, Discord...", width=400)
        self.ent_name.pack(anchor="w", padx=20, pady=(0, 6))
        
        lbl_type = ctk.CTkLabel(main_f, text="Tipo de Aplicación:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_type.pack(anchor="w", padx=20, pady=(3, 2))
        
        self.opt_type = ctk.CTkOptionMenu(
            main_f,
            values=["API", "App nativo", "Programa externo", "Script"],
            width=250,
            fg_color="#1c2541",
            button_color="#00e5ff",
            button_hover_color="#00a8ff"
        )
        self.opt_type.set("Programa externo")
        self.opt_type.pack(anchor="w", padx=20, pady=(0, 6))
        
        lbl_path = ctk.CTkLabel(main_f, text="Ruta o Ejecutable del Sistema / Script:", font=("Segoe UI", 11), text_color="#a5b1c2")
        lbl_path.pack(anchor="w", padx=20, pady=(3, 2))
        
        path_frame = ctk.CTkFrame(main_f, fg_color="transparent")
        path_frame.pack(fill="x", padx=20, pady=(0, 15))
        
        self.ent_path = ctk.CTkEntry(path_frame, placeholder_text="C:\\Ruta\\al\\programa.exe o script.py", width=300)
        self.ent_path.pack(side="left")
        
        def browse_path():
            p = filedialog.askopenfilename(
                title="Seleccionar Ejecutable o Script",
                filetypes=[
                    ("Ejecutables y Scripts", "*.exe;*.py;*.pyw;*.bat;*.cmd;*.ps1"),
                    ("Scripts de Python (*.py, *.pyw)", "*.py;*.pyw"),
                    ("Archivos Batch (*.bat, *.cmd)", "*.bat;*.cmd"),
                    ("Scripts de PowerShell (*.ps1)", "*.ps1"),
                    ("Ejecutables (*.exe)", "*.exe"),
                    ("Todos los archivos", "*.*")
                ]
            )
            if p:
                self.ent_path.delete(0, "end")
                self.ent_path.insert(0, p)
                if p.lower().endswith(('.py', '.pyw', '.bat', '.cmd', '.ps1')):
                    self.opt_type.set("Script")
                
        btn_browse = ctk.CTkButton(
            path_frame, text="Examinar", font=("Segoe UI", 10),
            fg_color="#1c2541", hover_color="#3a0ca3", text_color="#ffffff",
            width=90, command=browse_path
        )
        btn_browse.pack(side="right")
        
        btn_frame = ctk.CTkFrame(main_f, fg_color="transparent")
        btn_frame.pack(fill="x", padx=20, pady=(5, 10))
        
        btn_add = ctk.CTkButton(
            btn_frame, text="Registrar", font=("Segoe UI", 11, "bold"),
            fg_color="#2ed573", hover_color="#26af5f", text_color="#0a0f1d",
            width=180, command=self.add_app
        )
        btn_add.pack(side="left", padx=(0, 10))
        
        btn_cancel = ctk.CTkButton(
            btn_frame, text="Cancelar", font=("Segoe UI", 11, "bold"),
            fg_color="#718093", hover_color="#57606f", text_color="#ffffff",
            width=180, command=self.destroy
        )
        btn_cancel.pack(side="right")

    def add_app(self):
        name = self.ent_name.get().strip()
        app_type = self.opt_type.get()
        path = self.ent_path.get().strip()
        
        if not name:
            messagebox.showerror("Error", "El nombre de la aplicación no puede estar vacío.")
            return
            
        apps = self.parent.config.get("apps", [])
        for app in apps:
            if app.get("name", "").lower() == name.lower():
                messagebox.showerror("Error", f"Ya existe una aplicación registrada con el nombre '{name}'.")
                return
                
        apps.append({"name": name, "path": path, "type": app_type})
        self.parent.config["apps"] = apps
        save_config(self.parent.config)
        self.parent.refresh_apps_list()
        self.parent.init_ai_client()
        self.parent.console_log(f"Nueva aplicación registrada: '{name}' [{app_type}]")
        self.destroy()


class AddScheduleWindow(ctk.CTkToplevel):
    """Modal Stark para crear manualmente Temporizadores, Recordatorios, Alarmas o Rutinas IA."""

    def __init__(self, parent):
        super().__init__(parent)
        self.parent = parent
        self.title("Nueva Programación — J.A.R.V.I.S.")
        self.geometry("520x510")
        self.minsize(460, 470)
        self.configure(fg_color="#0a0f1d")
        self.transient(parent)
        self.grab_set()

        ctk.CTkLabel(
            self,
            text="⏰ NUEVA PROGRAMACIÓN STARK",
            font=("Segoe UI", 16, "bold"),
            text_color="#00e5ff"
        ).pack(anchor="w", padx=22, pady=(18, 10))

        ctk.CTkLabel(self, text="Tipo de programación:", font=("Segoe UI", 12, "bold"), text_color="#a5b1c2").pack(anchor="w", padx=22, pady=(4, 2))
        self.seg_type = ctk.CTkSegmentedButton(
            self,
            values=["⏳ Temporizador", "🔔 Recordatorio", "⏰ Alarma", "🤖 Rutina IA"],
            selected_color="#00a8ff",
            command=self._on_type_change
        )
        self.seg_type.set("⏳ Temporizador")
        self.seg_type.pack(fill="x", padx=22, pady=(0, 10))

        ctk.CTkLabel(self, text="Título / Mensaje de aviso:", font=("Segoe UI", 12, "bold"), text_color="#a5b1c2").pack(anchor="w", padx=22, pady=(2, 2))
        self.ent_title = ctk.CTkEntry(
            self,
            placeholder_text="Ej: Revisar la entrega / Rutina matutina de música",
            fg_color="#080c16",
            border_color="#1b2538",
            height=34
        )
        self.ent_title.pack(fill="x", padx=22, pady=(0, 10))

        # Timing frame (switches between delay minutes vs HH:MM + repeat)
        self.time_box = ctk.CTkFrame(self, fg_color="#0e1726", border_width=1, border_color="#1b2538", corner_radius=8)
        self.time_box.pack(fill="x", padx=22, pady=(0, 10))

        self.row_delay = ctk.CTkFrame(self.time_box, fg_color="transparent")
        ctk.CTkLabel(self.row_delay, text="En cuántos minutos:", font=("Segoe UI", 12), text_color="#ecf0f1").pack(side="left", padx=(12, 8), pady=10)
        self.ent_minutes = ctk.CTkEntry(self.row_delay, width=90, fg_color="#080c16", border_color="#1b2538")
        self.ent_minutes.insert(0, "15")
        self.ent_minutes.pack(side="left", pady=10)
        ctk.CTkLabel(self.row_delay, text="min (admite decimales, ej. 0.5 = 30s)", font=("Segoe UI", 10), text_color="#57606f").pack(side="left", padx=8)

        self.row_clock = ctk.CTkFrame(self.time_box, fg_color="transparent")
        ctk.CTkLabel(self.row_clock, text="Hora (24h HH:MM):", font=("Segoe UI", 12), text_color="#ecf0f1").pack(side="left", padx=(12, 8), pady=10)
        self.ent_hhmm = ctk.CTkEntry(self.row_clock, width=90, placeholder_text="08:00", fg_color="#080c16", border_color="#1b2538")
        self.ent_hhmm.insert(0, "08:00")
        self.ent_hhmm.pack(side="left", pady=10)

        ctk.CTkLabel(self.row_clock, text="Repetir:", font=("Segoe UI", 12), text_color="#ecf0f1").pack(side="left", padx=(14, 6), pady=10)
        self.opt_repeat = ctk.CTkOptionMenu(
            self.row_clock,
            values=["Una vez", "Todos los días", "Lunes a Viernes", "Fines de semana"],
            width=145
        )
        self.opt_repeat.set("Todos los días")
        self.opt_repeat.pack(side="left", padx=(0, 10), pady=10)

        # Optional autonomous AI command box
        ctk.CTkLabel(
            self,
            text="Acción automática de J.A.R.V.I.S. al activarse (opcional, para Rutinas IA):",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2"
        ).pack(anchor="w", padx=22, pady=(2, 2))
        self.txt_ai_cmd = ctk.CTkTextbox(self, height=78, fg_color="#080c16", border_width=1, border_color="#1b2538", font=("Segoe UI", 12))
        self.txt_ai_cmd.pack(fill="x", padx=22, pady=(0, 14))

        btn_row = ctk.CTkFrame(self, fg_color="transparent")
        btn_row.pack(fill="x", padx=22, pady=(4, 14))
        ctk.CTkButton(
            btn_row,
            text="GUARDAR PROGRAMACIÓN",
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            font=("Segoe UI", 12, "bold"),
            height=38,
            command=self._save
        ).pack(side="right")
        ctk.CTkButton(
            btn_row,
            text="Cancelar",
            fg_color="#1e272e",
            hover_color="#2f3640",
            width=95,
            height=38,
            command=self.destroy
        ).pack(side="right", padx=(0, 8))

        self._on_type_change("⏳ Temporizador")

    def _on_type_change(self, val):
        self.row_delay.pack_forget()
        self.row_clock.pack_forget()
        if "Temporizador" in val:
            self.row_delay.pack(fill="x")
        else:
            self.row_clock.pack(fill="x")
            if "Recordatorio" in val:
                self.opt_repeat.set("Una vez")
            else:
                self.opt_repeat.set("Todos los días")

    def _save(self):
        sel = self.seg_type.get()
        title = self.ent_title.get().strip()
        ai_cmd = self.txt_ai_cmd.get("1.0", "end").strip()
        if not title:
            title = ai_cmd[:60] if ai_cmd else "Aviso de J.A.R.V.I.S."

        rep_map = {
            "Una vez": "once",
            "Todos los días": "daily",
            "Lunes a Viernes": "weekdays",
            "Fines de semana": "weekends",
        }
        if "Temporizador" in sel:
            try:
                mins = float(self.ent_minutes.get().strip().replace(",", "."))
                if mins <= 0:
                    raise ValueError()
            except Exception:
                messagebox.showerror("Valor inválido", "Ingrese un número de minutos mayor a 0.")
                return
            self.parent.schedule_manager.add_schedule(
                title=title,
                schedule_type="routine" if ai_cmd else "timer",
                delay_minutes=mins,
                repeat="once",
                ai_action_prompt=ai_cmd
            )
        else:
            hhmm = ScheduleManager._normalize_hhmm(self.ent_hhmm.get())
            if not hhmm:
                messagebox.showerror("Hora inválida", "Ingrese la hora en formato HH:MM (ej. 08:00 o 18:30).")
                return
            stype = "routine" if ("Rutina" in sel or ai_cmd) else ("alarm" if "Alarma" in sel else "reminder")
            self.parent.schedule_manager.add_schedule(
                title=title,
                schedule_type=stype,
                time_hhmm=hhmm,
                repeat=rep_map.get(self.opt_repeat.get(), "once"),
                ai_action_prompt=ai_cmd
            )

        self.parent.refresh_schedules_list()
        self.parent.show_toast("Programación guardada")
        self.destroy()


class JarvisApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        
        # Window properties (opens compact at 900x600 with collapsed sidebar; resizable down to 380x420)
        self.title("J.A.R.V.I.S. - Centro de Operaciones Stark")
        self.geometry("900x600")
        self.minsize(380, 420)
        self._compact_ui_mode = False
        self._chat_bubble_wrap = 550
        self._bubble_text_labels = []
        
        # Load configuration, Permanent User Memory, Persistent Chat History, and Background Schedule Engine
        self.config = load_config()
        self.chat_font_size = int(self.config.get("font_size", 13) or 13)
        self.memory_store = UserMemoryStore()
        self.chat_history_store = ConversationHistoryStore()
        self._active_ai_signature = None
        self.schedule_manager = ScheduleManager(on_trigger_callback=self._on_schedule_triggered)
        self._schedule_countdown_labels = []
        self.schedule_manager.start()
        
        # State tracking for image input/output & 3D models
        self.attached_image_path = None
        self.last_image_path = None
        self.images_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "images")
        self.models_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
        os.makedirs(self.images_dir, exist_ok=True)
        os.makedirs(self.models_dir, exist_ok=True)
        
        # State tracking for Live Talking & Wake Word ("Jarvis" / "Oye Jarvis")
        self.live_talking_active = False
        self.is_speaking_tts = False
        self.live_turn_busy = False
        self.live_is_capturing = False
        self.live_force_send_event = threading.Event()
        self.live_manual_force_send = False
        self.live_wake_active_until = 0.0
        self.live_user_bubble = None
        self._defer_actions_mode = False
        self._deferred_action_queue = []
        
        # Autonomous Computer Control Agent (OS Agent)
        self.computer_agent = ComputerAgent(
            config=self.config,
            console_log_callback=self.console_log,
            confirmation_callback=self.ask_risk_confirmation,
            open_app_callback=lambda app_name: self.open_app_by_name(app_name, notify=False, reuse_existing=True, allow_defer=False)
        )
        self.bind("<Escape>", lambda e: self.abort_computer_control())
        
        # Initialize AI client if API key exists
        self.jarvis_ai = None
        self.init_ai_client()
        
        # Setup Layout grid
        self.grid_columnconfigure(0, weight=0) # Sidebar
        self.grid_columnconfigure(1, weight=1) # Main View
        self.grid_rowconfigure(0, weight=1)
        
        # Tracks active view & collapsible sidebar state (collapsed by default on startup)
        self.active_frame = None
        self.active_button = None
        self.sidebar_collapsed = True
        self.sidebar_expanded_width = 220
        self.sidebar_collapsed_width = 68
        self._sidebar_anim_id = None
        self.bind("<Control-b>", lambda e: self.toggle_sidebar())
        
        # Build UI Components
        self.setup_sidebar()
        self.setup_views()
        
        # Show default tab (Chat) & bind responsive layout handler
        self.show_view("chat", self.btn_tab_chat)
        self.bind("<Configure>", self._on_window_resize)
        self._print_startup_terminal_banner()

    def _on_window_resize(self, event=None):
        """Adapts paddings, button widths, sidebar, and bubble wrap lengths when resized small."""
        if event is not None and event.widget is not self:
            return
        try:
            win_w = self.winfo_width()
            if win_w <= 1:
                return
            is_compact = win_w < 680

            # Dynamically update wraplength for chat bubbles & live transcript
            side_w = self.sidebar_collapsed_width if (self.sidebar_collapsed or is_compact) else self.sidebar_expanded_width
            avail_w = max(240, win_w - side_w - (24 if is_compact else 48))
            new_wrap = max(180, min(550, avail_w - 85))
            if abs(new_wrap - self._chat_bubble_wrap) >= 25:
                self._chat_bubble_wrap = new_wrap
                alive_lbls = []
                for lbl in self._bubble_text_labels:
                    try:
                        if lbl.winfo_exists():
                            if hasattr(lbl, "set_wrap_px"):
                                lbl.set_wrap_px(new_wrap)
                            else:
                                lbl.configure(wraplength=new_wrap)
                            alive_lbls.append(lbl)
                    except Exception:
                        pass
                self._bubble_text_labels = alive_lbls
                if hasattr(self, "lbl_live_transcript"):
                    self.lbl_live_transcript.configure(wraplength=max(180, avail_w - 30))

            if is_compact == self._compact_ui_mode:
                return
            self._compact_ui_mode = is_compact

            if is_compact:
                # Auto-collapse sidebar so compact window has maximum content space
                if not self.sidebar_collapsed:
                    self.sidebar_collapsed = True
                    self._apply_sidebar_content_mode(True)
                    self.sidebar_frame.configure(width=self.sidebar_collapsed_width)

                if self.active_frame:
                    self.active_frame.grid_configure(padx=8, pady=8)
                if hasattr(self, "suggest_frame"):
                    self.suggest_frame.grid_remove()
                if hasattr(self, "btn_clear_chat"):
                    self.btn_clear_chat.configure(text="🗑", width=36)
                if hasattr(self, "btn_attach"):
                    self.btn_attach.configure(text="📷", width=38)
                if hasattr(self, "btn_live_talk"):
                    self.btn_live_talk.configure(
                        text="🔴" if self.live_talking_active else "🎙️",
                        width=42
                    )
                if hasattr(self, "btn_send") and "DETENER" not in self.btn_send.cget("text"):
                    self.btn_send.configure(text="➤", width=48)
                if hasattr(self, "lbl_live_badge"):
                    self.lbl_live_badge.configure(text="🔴")
                if hasattr(self, "btn_live_send_now"):
                    self.btn_live_send_now.configure(text="📨", width=34)
                if hasattr(self, "btn_live_stop"):
                    self.btn_live_stop.configure(text="✕", width=30)
            else:
                if self.active_frame:
                    self.active_frame.grid_configure(padx=20, pady=20)
                if hasattr(self, "suggest_frame"):
                    self.suggest_frame.grid()
                if hasattr(self, "btn_clear_chat"):
                    self.btn_clear_chat.configure(text="🗑 Limpiar chat", width=110)
                if hasattr(self, "btn_attach"):
                    self.btn_attach.configure(text="📷 Adjuntar", width=90)
                if hasattr(self, "btn_live_talk"):
                    self.btn_live_talk.configure(
                        text="🔴 En Vivo" if self.live_talking_active else "🎙️ Live Talking",
                        width=115
                    )
                if hasattr(self, "btn_send") and "DETENER" not in self.btn_send.cget("text"):
                    self.btn_send.configure(text="ENVIAR", width=100)
                if hasattr(self, "lbl_live_badge"):
                    self.lbl_live_badge.configure(text="🔴 LIVE TALKING")
                if hasattr(self, "btn_live_send_now"):
                    self.btn_live_send_now.configure(text="📨 Enviar ya", width=88)
                if hasattr(self, "btn_live_stop"):
                    self.btn_live_stop.configure(text="Detener ✕", width=75)
        except Exception as ex:
            logger.debug(f"Resize layout note: {ex}")

    def _print_startup_terminal_banner(self):
        """Displays a styled terminal banner on startup inspired by windows_ai_controller."""
        if _JARVIS_CONSOLE is None:
            return
        provider = self.config.get("ai_provider", "DeepSeek")
        model = (
            self.config.get("deepseek_model", "deepseek-v4-pro")
            if provider == "DeepSeek"
            else self.config.get("gemini_model", "gemini-3.5-flash")
        )
        apps_count = len(self.config.get("apps", []))
        banner = (
            "\n"
            "╔════════════════════════════════════════════════════════════════════╗\n"
            "║            J.A.R.V.I.S. — CENTRO DE OPERACIONES STARK              ║\n"
            "║     Multimodal (DeepSeek / Gemini) | PyAutoGUI | Live Talking      ║\n"
            "╚════════════════════════════════════════════════════════════════════╝"
        )
        _JARVIS_CONSOLE.print(f"[bold cyan]{banner}[/bold cyan]")
        _JARVIS_CONSOLE.print("[bold yellow]⚡ PROTOCOLOS ACTIVOS EN TERMINAL:[/bold yellow]")
        _JARVIS_CONSOLE.print(
            f"  • [bold white]Núcleo IA:[/bold white] [bold green]{_rich_escape(provider)}[/bold green] "
            f"([cyan]{_rich_escape(model)}[/cyan]) | [bold white]Apps autorizadas:[/bold white] [cyan]{apps_count}[/cyan]"
        )
        _JARVIS_CONSOLE.print("  • Monitoreo en vivo de razonamiento IA, acciones y verificación visual de pasos")
        _JARVIS_CONSOLE.print(
            "  • [bold red]Kill Switch:[/bold red] Presiona la tecla "
            "[bold white on red] Esc [/bold white on red] en cualquier momento para abortar el control autónomo\n"
        )

    def build_effective_system_prompt(self) -> str:
        """Builds the complete system prompt combining personality, user profile, permanent memories, security, and tools."""
        sys_prompt = self.config.get("system_prompt", "")
        user_name = str(self.config.get("user_name", "") or "").strip()
        user_title = str(self.config.get("user_title", "Señor") or "Señor").strip()
        about_me = str(self.config.get("about_me", "") or "").strip()
        personality = str(self.config.get("personality_style", "Clásico Stark (Sofisticado y leal)") or "")
        resp_len = str(self.config.get("response_length", "Equilibrada") or "Equilibrada")

        address_as = user_name if (user_title.lower() in ("mi nombre", "nombre") and user_name) else user_title
        persona_block = (
            "\n\nPERSONALIZACIÓN Y COMPORTAMIENTO CONFIGURADO POR EL USUARIO:\n"
            f"- Dirígete al usuario como: '{address_as}'"
            + (f" (Nombre real del usuario: {user_name})" if user_name else "")
            + f"\n- Estilo de personalidad: {personality}\n"
            f"- Longitud preferida de respuesta: {resp_len}\n"
        )
        if about_me:
            persona_block += f"\nCOSAS SOBRE EL USUARIO (PERFIL PERMANENTE):\n{about_me}\n"

        memories_txt = self.memory_store.format_for_prompt() if hasattr(self, "memory_store") else ""
        if memories_txt:
            persona_block += f"\nMEMORIA A LARGO PLAZO APRENDIDA SOBRE EL USUARIO:\n{memories_txt}\n"
        else:
            persona_block += "\nMEMORIA A LARGO PLAZO APRENDIDA SOBRE EL USUARIO:\n(Aún no hay recuerdos guardados; usa 'save_user_memory' cuando el usuario te cuente gustos o datos importantes.)\n"

        apps = self.config.get("apps", [])
        if apps:
            apps_lines = [f"- {a.get('name', '')} ({a.get('type', 'Programa externo')})" for a in apps]
            apps_context = (
                "\n\nAplicaciones y scripts autorizados actualmente en tu Central de Aplicaciones:\n"
                + "\n".join(apps_lines)
                + "\n\nPOLÍTICA ESTRICTA DE SEGURIDAD (PROTOCOLO STARK):\n"
                "ÚNICAMENTE tienes permitido abrir, ejecutar o interactuar con las aplicaciones o scripts que se encuentran en esta lista autorizada anterior. "
                "Si el usuario te solicita abrir o usar un programa externo que NO está en esta lista (por ejemplo, 'bloc de notas', 'notepad', 'calculadora', o cualquier otro no listado), "
                "NO es que no puedas abrirlo o que no lo encuentres: ES QUE NO ESTÁ PERMITIDO por protocolos de seguridad de Stark Industries. "
                "En tales casos, DEBES responder de forma clara y directa indicando que no tienes permitido abrirlo por políticas de seguridad, ya que no se encuentra registrado en la Central de Aplicaciones."
            )
        else:
            apps_context = ""

        computer_and_memory_instruction = (
            "\n\nCONTINUIDAD DE LA CONVERSACIÓN, MEMORIA PERMANENTE Y PROGRAMACIONES:\n"
            "0. CONTINUIDAD ESTRICTA DEL HILO CONVERSACIONAL: Presta máxima atención a TODO el historial de mensajes de esta conversación (y al resumen previo si existe). "
            "Recuerda de qué están hablando, los nombres, cifras, decisiones, archivos o tareas recientes, y resuelve referencias implícitas ('eso', 'lo anterior', 'haz lo mismo con X') sin pedirle al usuario que repita lo que ya dijo.\n"
            "1. MEMORIA A LARGO PLAZO (`save_user_memory` / `delete_user_memory`): Cada vez que el usuario comparta una preferencia, gusto, proyecto importante o dato personal (ej. canción favorita, comida favorita, correo, carrera, horarios, nombres clave), guárdalo proactivamente con `save_user_memory` para recordarlo para siempre.\n"
            "2. PROGRAMACIONES (`create_schedule` / `manage_schedules`):\n"
            "   - Si pide un aviso o temporizador relativo (ej. 'avísame en 15 minutos que revise la entrega'), invoca `create_schedule` con `schedule_type='timer'`, `delay_minutes=15`, `title='Revisar la entrega'`.\n"
            "   - Si pide una alarma o rutina automática recurrente (ej. 'quiero que todas las mañanas a las 8 am reproduzcas en YouTube mi canción favorita'):\n"
            "     * Revisa primero tu sección de PERFIL y MEMORIA A LARGO PLAZO para ver si ya conoces su canción favorita.\n"
            "     * Si YA la conoces, invoca directamente `create_schedule` con `schedule_type='routine'`, `time_hhmm='08:00'`, `repeat='daily'` y `ai_action_prompt='En Chrome entra a YouTube y reproduce <nombre de su canción favorita>'`.\n"
            "     * Si NO conoces aún su canción favorita, hazle UNA SOLA pregunta breve ('¿Cuál es su canción favorita para guardarla en mi memoria y programar la rutina de las 8:00 AM?'); cuando te responda, guárdala con `save_user_memory` y crea la programación con `create_schedule` sin preguntar nada más.\n\n"
            "CONTROL AUTÓNOMO DEL SISTEMA OPERATIVO Y DISEÑO CAD:\n"
            "Tienes la capacidad de controlar activamente la computadora (UI Automation + Visión, mouse y teclado) usando la herramienta 'control_computer'. "
            "Solo puedes usar esta herramienta con aplicaciones autorizadas en tu lista.\n"
            "- DISEÑO DE PIEZAS CAD ('Image to model (CAD)'): Cuando el usuario te pida diseñar o crear un modelo CAD / pieza mecánica o funcional (por ejemplo, un soporte de celular, soporte, carcasa, caja, adaptador, con o sin un boceto a crayón, imagen o blueprint), NO devuelvas el archivo por chat: invoca 'control_computer' con `target_app='Image to model (CAD)'` y describe claramente en `task_description` que debe escribir el Nombre del Modelo, llenar el campo 'Especificaciones / Medidas en mm', cargar el boceto si aplica (si el usuario adjuntó imagen en este mensaje ya aparecerá precargada o puede pulsar '📎 Del Chat'), hacer clic en 'Crear Modelo CAD' y esperar a que termine el plano técnico.\n"
            "- MODELOS 3D ORGÁNICOS / ARTÍSTICOS ('Image to model (Trippo 3d)'): Usa `generate_3d_model` o 'Image to model (Trippo 3d)' cuando pida esculturas, personajes o mallas orgánicas Tripo3D.\n"
            "- Cuando el usuario te pida hacer algo AHORA MISMO en cualquier otro programa autorizado (ej. 'en Chrome busca X', 'en Blender haz X'), invoca 'control_computer' indicando 'target_app'. "
            "Al invocar herramientas, responde con una confirmación breve y natural.\n\n"
            "PROTOCOLO DE CLARIFICACIÓN INTELIGENTE (UNA SOLA PREGUNTA):\n"
            "1. Si falta un dato personal indispensable (ej. 'ordena una pizza' sin decir de qué tipo, y tampoco está en tu memoria), NO invoques herramientas aún: haz UNA SOLA pregunta breve.\n"
            "2. En cuanto el usuario responda tu pregunta, PROHIBIDO volver a preguntar: ejecuta de inmediato.\n"
            "3. Si la petición ya es específica (ej. 'escribe algo sobre energías renovables'), NO preguntes nada y hazlo directamente."
        )
        return (sys_prompt or "") + persona_block + apps_context + computer_and_memory_instruction

    def _restore_history_into_ai_client(self):
        """Loads persisted conversation turns and rolling summary into the active AI client."""
        if not self.jarvis_ai or not hasattr(self, "chat_history_store"):
            return
        if hasattr(self.jarvis_ai, "load_conversation_turns"):
            try:
                snap = self.chat_history_store.get_context_snapshot()
                if snap.get("turns") or snap.get("rolling_summary"):
                    self.jarvis_ai.load_conversation_turns(
                        snap.get("turns", []),
                        rolling_summary=snap.get("rolling_summary", "")
                    )
            except Exception as ex:
                logger.error(f"Failed restoring chat history into AI client: {ex}")

    def _record_async_jarvis_message(self, text: str):
        """Records asynchronous J.A.R.V.I.S. outputs (PC task completions, alerts) into AI memory and disk."""
        clean = str(text or "").strip()
        if not clean:
            return
        if hasattr(self, "chat_history_store") and self.chat_history_store:
            self.chat_history_store.append_turn("assistant", clean)
        if self.jarvis_ai and hasattr(self.jarvis_ai, "append_assistant_context"):
            self.jarvis_ai.append_assistant_context(clean)

    def init_ai_client(self):
        """Initializes or updates the active AI client while preserving ongoing conversation history."""
        provider = self.config.get("ai_provider", "DeepSeek")
        effective_sys_prompt = self.build_effective_system_prompt()

        active_key = (
            self.config.get("deepseek_api_key")
            if provider == "DeepSeek"
            else self.config.get("gemini_api_key")
        )
        active_model = (
            self.config.get("deepseek_model", "deepseek-v4-pro")
            if provider == "DeepSeek"
            else self.config.get("gemini_model", "gemini-3.5-flash")
        )
        new_sig = (provider, active_model, active_key or "")

        # If same provider/model/key is already active, update system prompt in-place without wiping memory!
        if self.jarvis_ai is not None and getattr(self, "_active_ai_signature", None) == new_sig:
            if hasattr(self.jarvis_ai, "update_system_instruction"):
                self.jarvis_ai.update_system_instruction(effective_sys_prompt)
            return

        def open_app_callback(app_name):
            return self.open_app_by_name(app_name)

        def generate_image_callback(prompt):
            return self.trigger_image_generation(prompt)

        def generate_3d_model_callback(model_name, image_path=""):
            return self.trigger_tripo3d_generation(image_path=image_path, model_name=model_name)

        def control_computer_callback(task_description, target_app=""):
            return self.trigger_computer_control(task_description, target_app)

        def save_memory_callback(key, value, category="preferencia"):
            return self.handle_save_memory_tool(key, value, category)

        def delete_memory_callback(key):
            return self.handle_delete_memory_tool(key)

        def create_schedule_callback(title, schedule_type="reminder", delay_minutes=0.0, time_hhmm="", repeat="once", ai_action_prompt=""):
            return self.handle_create_schedule_tool(
                title=title,
                schedule_type=schedule_type,
                delay_minutes=delay_minutes,
                time_hhmm=time_hhmm,
                repeat=repeat,
                ai_action_prompt=ai_action_prompt
            )

        def manage_schedules_callback(action="list", target=""):
            return self.handle_manage_schedules_tool(action, target)

        if provider == "DeepSeek":
            api_key = self.config.get("deepseek_api_key")
            model = self.config.get("deepseek_model", "deepseek-v4-pro")
            if api_key:
                try:
                    self.jarvis_ai = JarvisDeepSeekAI(
                        api_key=api_key,
                        model_name=model,
                        system_instruction=effective_sys_prompt,
                        open_app_callback=open_app_callback,
                        generate_image_callback=generate_image_callback,
                        generate_3d_model_callback=generate_3d_model_callback,
                        control_computer_callback=control_computer_callback,
                        save_memory_callback=save_memory_callback,
                        delete_memory_callback=delete_memory_callback,
                        create_schedule_callback=create_schedule_callback,
                        manage_schedules_callback=manage_schedules_callback,
                    )
                    logger.info(f"DeepSeek AI Client ({model}) initialized successfully.")
                except Exception as e:
                    logger.error(f"Failed to initialize DeepSeek Client: {e}")
                    self.jarvis_ai = None
            else:
                self.jarvis_ai = None
        else:
            api_key = self.config.get("gemini_api_key")
            model = self.config.get("gemini_model", "gemini-3.5-flash")
            if api_key:
                try:
                    self.jarvis_ai = JarvisAI(
                        api_key=api_key,
                        model_name=model,
                        system_instruction=effective_sys_prompt,
                        open_app_callback=open_app_callback,
                        generate_image_callback=generate_image_callback,
                        generate_3d_model_callback=generate_3d_model_callback,
                        control_computer_callback=control_computer_callback,
                        save_memory_callback=save_memory_callback,
                        delete_memory_callback=delete_memory_callback,
                        create_schedule_callback=create_schedule_callback,
                        manage_schedules_callback=manage_schedules_callback,
                    )
                    logger.info(f"Gemini AI Client ({model}) initialized successfully.")
                except Exception as e:
                    logger.error(f"Failed to initialize Gemini Client: {e}")
                    self.jarvis_ai = None
            else:
                self.jarvis_ai = None

        if self.jarvis_ai is not None:
            self._active_ai_signature = new_sig
            self._restore_history_into_ai_client()
        else:
            self._active_ai_signature = None

    def init_gemini_client(self):
        """Backward compatibility alias."""
        self.init_ai_client()

    def setup_sidebar(self):
        """Creates the collapsible sidebar frame with toggle button, branding, navigation, and status."""
        initial_side_w = self.sidebar_collapsed_width if self.sidebar_collapsed else self.sidebar_expanded_width
        self.sidebar_frame = ctk.CTkFrame(
            self,
            width=initial_side_w,
            corner_radius=0,
            fg_color="#0a0f1d",
            border_width=1,
            border_color="#141e33"
        )
        self.sidebar_frame.grid(row=0, column=0, sticky="nsew")
        self.sidebar_frame.grid_propagate(False)
        self.sidebar_frame.grid_columnconfigure(0, weight=1)
        self.sidebar_frame.grid_rowconfigure(0, weight=0)  # Top Header + Collapse Toggle
        self.sidebar_frame.grid_rowconfigure(1, weight=1)  # Navigation Buttons
        self.sidebar_frame.grid_rowconfigure(2, weight=0)  # System Status Indicator

        # Header container (Branding + Collapse Toggle Button)
        self.sidebar_header = ctk.CTkFrame(self.sidebar_frame, fg_color="transparent")
        self.sidebar_header.grid(row=0, column=0, sticky="ew", padx=12, pady=(20, 12))

        self.brand_frame = ctk.CTkFrame(self.sidebar_header, fg_color="transparent")
        self.brand_frame.pack(side="left", fill="x", expand=True)

        self.logo_lbl = ctk.CTkLabel(
            self.brand_frame,
            text="J.A.R.V.I.S.",
            font=("Segoe UI", 22, "bold"),
            text_color="#00e5ff",
            anchor="w"
        )
        self.logo_lbl.pack(anchor="w", padx=(6, 0))

        self.subtitle_lbl = ctk.CTkLabel(
            self.brand_frame,
            text="STARK INDUSTRIES",
            font=("Segoe UI", 9, "bold"),
            text_color="#ffb300",
            anchor="w"
        )
        self.subtitle_lbl.pack(anchor="w", padx=(6, 0))

        self.btn_toggle_sidebar = ctk.CTkButton(
            self.sidebar_header,
            text="◀",
            width=34,
            height=34,
            corner_radius=8,
            font=("Segoe UI", 13, "bold"),
            fg_color="#101827",
            hover_color="#1c2541",
            text_color="#00e5ff",
            border_width=1,
            border_color="#1b2538",
            command=self.toggle_sidebar
        )
        self.btn_toggle_sidebar.pack(side="right", padx=(4, 2))

        # Navigation Buttons Frame
        self.nav_frame = ctk.CTkFrame(self.sidebar_frame, fg_color="transparent")
        self.nav_frame.grid(row=1, column=0, sticky="nsew", padx=10, pady=10)

        # Chat Button
        self.btn_tab_chat = ctk.CTkButton(
            self.nav_frame,
            text="💬   Chat",
            anchor="w",
            font=("Segoe UI", 14, "bold"),
            height=42,
            fg_color="transparent",
            text_color="#a5b1c2",
            hover_color="#1e272e",
            command=lambda: self.show_view("chat", self.btn_tab_chat)
        )
        self.btn_tab_chat.pack(fill="x", pady=5)

        # Apps Button
        self.btn_tab_apps = ctk.CTkButton(
            self.nav_frame,
            text="🚀   Apps",
            anchor="w",
            font=("Segoe UI", 14, "bold"),
            height=42,
            fg_color="transparent",
            text_color="#a5b1c2",
            hover_color="#1e272e",
            command=lambda: self.show_view("apps", self.btn_tab_apps)
        )
        self.btn_tab_apps.pack(fill="x", pady=5)

        # Schedules Button (Timers, Alarms, Reminders & Routines)
        self.btn_tab_schedules = ctk.CTkButton(
            self.nav_frame,
            text="⏰   Programaciones",
            anchor="w",
            font=("Segoe UI", 14, "bold"),
            height=42,
            fg_color="transparent",
            text_color="#a5b1c2",
            hover_color="#1e272e",
            command=lambda: self.show_view("schedules", self.btn_tab_schedules)
        )
        self.btn_tab_schedules.pack(fill="x", pady=5)

        # Config Button
        self.btn_tab_config = ctk.CTkButton(
            self.nav_frame,
            text="⚙️   Configuración",
            anchor="w",
            font=("Segoe UI", 14, "bold"),
            height=42,
            fg_color="transparent",
            text_color="#a5b1c2",
            hover_color="#1e272e",
            command=lambda: self.show_view("config", self.btn_tab_config)
        )
        self.btn_tab_config.pack(fill="x", pady=5)

        # Status / Connection indicator at the bottom of sidebar
        self.status_frame = ctk.CTkFrame(self.sidebar_frame, fg_color="#0e1726", height=60, corner_radius=8)
        self.status_frame.grid(row=2, column=0, padx=14, pady=20, sticky="ew")
        self.status_frame.pack_propagate(False)

        self.status_title = ctk.CTkLabel(
            self.status_frame,
            text="ESTADO DEL SISTEMA",
            font=("Segoe UI", 10, "bold"),
            text_color="#57606f"
        )
        self.status_title.pack(anchor="w", padx=10, pady=(5, 2))

        # AI Status Line
        self.gemini_status_frame = ctk.CTkFrame(self.status_frame, fg_color="transparent")
        self.gemini_status_frame.pack(fill="x", padx=10)

        self.gemini_dot = ctk.CTkLabel(self.gemini_status_frame, text="●", text_color="red", font=("Segoe UI", 14))
        self.gemini_dot.pack(side="left")
        self.gemini_status_lbl = ctk.CTkLabel(self.gemini_status_frame, text=" IA: Desconectada", font=("Segoe UI", 11), text_color="#a5b1c2")
        self.gemini_status_lbl.pack(side="left")

        self.update_system_status()
        if self.sidebar_collapsed:
            self._apply_sidebar_content_mode(True)

    def _apply_sidebar_content_mode(self, collapsed):
        """Updates inner sidebar labels, alignments, and paddings for collapsed vs expanded mode."""
        if collapsed:
            self.brand_frame.pack_forget()
            self.sidebar_header.grid_configure(padx=8, pady=(20, 12))
            self.btn_toggle_sidebar.pack_configure(side="top", padx=0)
            self.btn_toggle_sidebar.configure(text="☰", width=44, height=38)

            self.nav_frame.grid_configure(padx=8)
            self.btn_tab_chat.configure(text="💬", anchor="center", font=("Segoe UI", 16))
            self.btn_tab_apps.configure(text="🚀", anchor="center", font=("Segoe UI", 16))
            self.btn_tab_schedules.configure(text="⏰", anchor="center", font=("Segoe UI", 16))
            self.btn_tab_config.configure(text="⚙️", anchor="center", font=("Segoe UI", 16))

            self.status_title.pack_forget()
            self.gemini_status_lbl.pack_forget()
            self.status_frame.configure(height=44)
            self.status_frame.grid_configure(padx=10, pady=20)
            self.gemini_status_frame.pack_configure(fill="both", expand=True, padx=0)
            self.gemini_dot.pack_configure(side="top", expand=True)
        else:
            self.sidebar_header.grid_configure(padx=12, pady=(20, 12))
            self.btn_toggle_sidebar.pack_forget()
            self.brand_frame.pack(side="left", fill="x", expand=True)
            self.btn_toggle_sidebar.configure(text="◀", width=34, height=34)
            self.btn_toggle_sidebar.pack(side="right", padx=(4, 2))

            self.nav_frame.grid_configure(padx=10)
            self.btn_tab_chat.configure(text="💬   Chat", anchor="w", font=("Segoe UI", 14, "bold"))
            self.btn_tab_apps.configure(text="🚀   Apps", anchor="w", font=("Segoe UI", 14, "bold"))
            self.btn_tab_schedules.configure(text="⏰   Programaciones", anchor="w", font=("Segoe UI", 14, "bold"))
            self.btn_tab_config.configure(text="⚙️   Configuración", anchor="w", font=("Segoe UI", 14, "bold"))

            self.gemini_status_frame.pack_forget()
            self.status_frame.configure(height=60)
            self.status_frame.grid_configure(padx=14, pady=20)
            self.status_title.pack(anchor="w", padx=10, pady=(5, 2))
            self.gemini_status_frame.pack(fill="x", expand=False, padx=10)
            self.gemini_dot.pack_configure(side="left", expand=False)
            self.gemini_status_lbl.pack(side="left")

    def toggle_sidebar(self):
        """Smoothly collapses or expands the navigation sidebar."""
        if self._sidebar_anim_id is not None:
            try:
                self.after_cancel(self._sidebar_anim_id)
            except Exception:
                pass
            self._sidebar_anim_id = None

        self.sidebar_collapsed = not self.sidebar_collapsed
        target_w = self.sidebar_collapsed_width if self.sidebar_collapsed else self.sidebar_expanded_width
        current_w = int(self.sidebar_frame.cget("width"))

        # Switch to compact icon mode immediately before shrinking so labels never clip
        if self.sidebar_collapsed:
            self._apply_sidebar_content_mode(True)

        steps = 6
        delta = (target_w - current_w) / steps

        def _animate_step(step_idx, cur_val):
            if step_idx >= steps:
                self.sidebar_frame.configure(width=target_w)
                if not self.sidebar_collapsed:
                    self._apply_sidebar_content_mode(False)
                self._sidebar_anim_id = None
                return

            next_val = cur_val + delta
            self.sidebar_frame.configure(width=int(round(next_val)))
            self._sidebar_anim_id = self.after(12, lambda: _animate_step(step_idx + 1, next_val))

        _animate_step(0, float(current_w))

    def update_system_status(self):
        """Updates the visual status dots and labels for the active AI provider."""
        provider = self.config.get("ai_provider", "DeepSeek")
        if self.jarvis_ai:
            self.gemini_dot.configure(text_color="#00e5ff")
            self.gemini_status_lbl.configure(text=f" {provider}: Conectado")
        else:
            self.gemini_dot.configure(text_color="#ff4757")
            self.gemini_status_lbl.configure(text=f" {provider}: Clave requerida")

    def setup_views(self):
        """Pre-initializes the views (frames) in the main display area."""
        self.views_container = ctk.CTkFrame(self, fg_color="#0f1423")
        self.views_container.grid(row=0, column=1, sticky="nsew", padx=0, pady=0)
        self.views_container.grid_columnconfigure(0, weight=1)
        self.views_container.grid_rowconfigure(0, weight=1)
        
        # Initialize different view frames
        self.view_chat = self.create_chat_view()
        self.view_apps = self.create_apps_view()
        self.view_schedules = self.create_schedules_view()
        self.view_config = self.create_config_view()
        self.apply_font_size(self.chat_font_size)
        self._tick_schedules_ui()

    def show_view(self, view_name, button_trigger):
        """Handles switching between frames and button highlight styles."""
        # Highlight button trigger
        if self.active_button:
            self.active_button.configure(fg_color="transparent", text_color="#a5b1c2")
        
        button_trigger.configure(fg_color="#1b2538", text_color="#00e5ff")
        self.active_button = button_trigger
        
        # Hide active view
        if self.active_frame:
            self.active_frame.grid_forget()
            
        # Show new view
        if view_name == "chat":
            self.active_frame = self.view_chat
        elif view_name == "apps":
            self.active_frame = self.view_apps
            self.refresh_apps_list()
        elif view_name == "schedules":
            self.active_frame = self.view_schedules
            self.refresh_schedules_list()
        elif view_name == "config":
            self.active_frame = self.view_config
            self.load_config_values_into_fields()
            
        pad = 8 if getattr(self, "_compact_ui_mode", False) else 20
        self.active_frame.grid(row=0, column=0, sticky="nsew", padx=pad, pady=pad)
        self.update_system_status()

    # ==========================================
    # VIEW: CHAT INTERFACE
    # ==========================================
    def create_chat_view(self):
        frame = ctk.CTkFrame(self.views_container, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=0) # Header
        frame.grid_rowconfigure(1, weight=1) # Chat History
        frame.grid_rowconfigure(2, weight=0) # Suggestions
        frame.grid_rowconfigure(3, weight=0) # Attachment Preview
        frame.grid_rowconfigure(4, weight=0) # Input Area
        
        # Header
        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        header.grid_columnconfigure(0, weight=1)

        title_col = ctk.CTkFrame(header, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="w")
        title = ctk.CTkLabel(title_col, text="CONSOLA DE COMUNICACIÓN", font=("Segoe UI", 18, "bold"), text_color="#00e5ff")
        title.pack(anchor="w")
        subtitle = ctk.CTkLabel(title_col, text="Enlace directo con el asistente de Inteligencia Artificial J.A.R.V.I.S.", font=("Segoe UI", 11), text_color="#57606f")
        subtitle.pack(anchor="w")

        self.btn_clear_chat = ctk.CTkButton(
            header,
            text="🗑 Limpiar chat",
            font=("Segoe UI", 11, "bold"),
            width=110,
            height=30,
            fg_color="#101827",
            hover_color="#e84118",
            text_color="#a5b1c2",
            border_width=1,
            border_color="#1b2538",
            command=self.clear_conversation_history
        )
        self.btn_clear_chat.grid(row=0, column=1, sticky="e", padx=(8, 0))
        
        # Chat History Scrollable Frame
        self.chat_scroll = ctk.CTkScrollableFrame(frame, fg_color="#080c16", border_width=1, border_color="#1b2538")
        self.chat_scroll.grid(row=1, column=0, sticky="nsew", pady=5)
        
        # Restore recent conversation bubbles from disk if available, otherwise show welcome greeting
        saved_turns = self.chat_history_store.list_turns(limit=24) if hasattr(self, "chat_history_store") else []
        if saved_turns:
            for t in saved_turns:
                sender_lbl = "Usuario" if t.get("role") == "user" else "J.A.R.V.I.S."
                self.add_chat_bubble(sender_lbl, t.get("content", ""))
        else:
            self.add_chat_bubble("J.A.R.V.I.S.", "Conexión establecida, Señor. Todos los sistemas en línea. ¿En qué puedo asistirle el día de hoy?")
        
        # Quick suggestions frame
        self.suggest_frame = ctk.CTkFrame(frame, fg_color="transparent")
        self.suggest_frame.grid(row=2, column=0, sticky="ew", pady=5)
        
        suggestions = [
            "Genera una imagen de un reactor arc futurista",
            "Analiza la imagen adjunta",
            "Genera un modelo 3D de esta imagen",
            "Abrir Blender"
        ]
        
        for i, text in enumerate(suggestions):
            btn = ctk.CTkButton(
                self.suggest_frame, 
                text=text, 
                font=("Segoe UI", 10), 
                fg_color="#101827", 
                hover_color="#1e272e",
                text_color="#00e5ff",
                border_width=1, 
                border_color="#1b2538",
                corner_radius=15,
                height=26,
                command=lambda t=text: self.send_suggestion(t)
            )
            btn.pack(side="left", padx=5)

        # Live Talking HUD Frame (shown when Live Talking is active)
        self.live_hud_frame = ctk.CTkFrame(frame, fg_color="#071526", border_width=1, border_color="#00e5ff", corner_radius=8)
        self.live_hud_frame.grid_columnconfigure(1, weight=1)
        
        self.lbl_live_badge = ctk.CTkLabel(
            self.live_hud_frame, 
            text="🔴 LIVE TALKING", 
            font=("Segoe UI", 11, "bold"), 
            text_color="#ff4757"
        )
        self.lbl_live_badge.grid(row=0, column=0, padx=(12, 6), pady=(6, 2), sticky="w")
        
        self.lbl_live_status = ctk.CTkLabel(
            self.live_hud_frame, 
            text="Iniciando sistema de audio...", 
            font=("Segoe UI", 11), 
            text_color="#00e5ff",
            anchor="w"
        )
        self.lbl_live_status.grid(row=0, column=1, sticky="w", padx=6, pady=(6, 2))
        
        self.btn_live_send_now = ctk.CTkButton(
            self.live_hud_frame,
            text="📨 Enviar ya",
            font=("Segoe UI", 10, "bold"),
            width=88,
            height=24,
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            text_color="#ffffff",
            command=self.force_send_live_turn
        )
        self.btn_live_send_now.grid(row=0, column=2, padx=(6, 4), pady=(6, 2), sticky="e")

        self.btn_live_stop = ctk.CTkButton(
            self.live_hud_frame, 
            text="Detener ✕", 
            font=("Segoe UI", 10, "bold"),
            width=75, 
            height=24, 
            fg_color="#e84118", 
            hover_color="#c23616", 
            text_color="#ffffff",
            command=self.stop_live_talking
        )
        self.btn_live_stop.grid(row=0, column=3, padx=(4, 12), pady=(6, 2), sticky="e")
        
        self.lbl_live_transcript = ctk.CTkLabel(
            self.live_hud_frame, 
            text="", 
            font=("Segoe UI", 12, "italic"), 
            text_color="#ecf0f1", 
            anchor="w",
            wraplength=700
        )
        self.lbl_live_transcript.grid(row=1, column=0, columnspan=4, sticky="ew", padx=12, pady=(0, 6))

        # Attachment preview bar (shown only when image is attached)
        self.attach_preview_frame = ctk.CTkFrame(frame, fg_color="#091428", border_width=1, border_color="#00e5ff", height=38)
        self.attach_preview_frame.grid_columnconfigure(1, weight=1)
        
        self.lbl_attach_icon = ctk.CTkLabel(self.attach_preview_frame, text="📎 Imagen adjunta:", font=("Segoe UI", 11, "bold"), text_color="#00e5ff")
        self.lbl_attach_icon.grid(row=0, column=0, padx=(10, 5), pady=4)
        
        self.lbl_attach_name = ctk.CTkLabel(self.attach_preview_frame, text="", font=("Segoe UI", 11), text_color="#ecf0f1", anchor="w")
        self.lbl_attach_name.grid(row=0, column=1, sticky="w", padx=5, pady=4)
        
        self.btn_attach_remove = ctk.CTkButton(
            self.attach_preview_frame, 
            text="✕ Quitar", 
            font=("Segoe UI", 10, "bold"),
            width=65, 
            height=24, 
            fg_color="#e84118", 
            hover_color="#c23616", 
            text_color="#ffffff",
            command=self.remove_attached_image
        )
        self.btn_attach_remove.grid(row=0, column=2, padx=(5, 10), pady=4)

        # Input Area Frame
        input_frame = ctk.CTkFrame(frame, fg_color="transparent")
        input_frame.grid(row=5, column=0, sticky="ew", pady=(5, 0))
        input_frame.grid_columnconfigure(0, weight=0) # Attach button
        input_frame.grid_columnconfigure(1, weight=0) # Live Talk button
        input_frame.grid_columnconfigure(2, weight=1) # Chat Entry
        input_frame.grid_columnconfigure(3, weight=0) # Send button
        
        self.btn_attach = ctk.CTkButton(
            input_frame, 
            text="📷 Adjuntar", 
            font=("Segoe UI", 11, "bold"),
            fg_color="#101827", 
            hover_color="#1c2541",
            text_color="#00e5ff",
            border_width=1,
            border_color="#1b2538",
            width=90,
            height=40,
            command=self.open_image_picker
        )
        self.btn_attach.grid(row=0, column=0, sticky="w", padx=(0, 6))

        self.btn_live_talk = ctk.CTkButton(
            input_frame,
            text="🎙️ Live Talking",
            font=("Segoe UI", 11, "bold"),
            fg_color="#101827",
            hover_color="#1c2541",
            text_color="#00e5ff",
            border_width=1,
            border_color="#1b2538",
            width=115,
            height=40,
            command=self.toggle_live_talking
        )
        self.btn_live_talk.grid(row=0, column=1, sticky="w", padx=(0, 8))

        self.chat_input = ctk.CTkEntry(
            input_frame, 
            placeholder_text="Ingrese comando o active Live Talking para hablar en vivo...", 
            font=("Segoe UI", 13),
            fg_color="#0b0f19",
            border_color="#1b2538",
            height=40
        )
        self.chat_input.grid(row=0, column=2, sticky="ew", padx=(0, 10))
        self.chat_input.bind("<Return>", lambda event: self.send_user_message())
        
        self.btn_send = ctk.CTkButton(
            input_frame, 
            text="ENVIAR", 
            font=("Segoe UI", 12, "bold"),
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            width=100,
            height=40,
            command=self.send_user_message
        )
        self.btn_send.grid(row=0, column=3, sticky="e")
        
        return frame

    def toggle_live_talking(self):
        """Toggles the continuous live talking session with J.A.R.V.I.S."""
        if not self.live_talking_active:
            self.start_live_talking()
        else:
            self.stop_live_talking()

    def start_live_talking(self):
        """Starts real-time voice capture, streaming transcription, AI reasoning and TTS output."""
        try:
            import sounddevice as sd
            import speech_recognition as sr
            import pyttsx3
        except ImportError as e:
            self.show_toast(f"Módulo faltante para Live Talking: {e}")
            return

        self.live_talking_active = True
        self.live_turn_busy = False
        self.live_is_capturing = False
        self.live_manual_force_send = False
        self.live_wake_active_until = 0.0
        self.live_force_send_event.clear()
        self.btn_live_talk.configure(
            text="🔴" if self._compact_ui_mode else "🔴 En Vivo",
            fg_color="#e84118",
            hover_color="#c23616",
            text_color="#ffffff",
            border_color="#ff4757"
        )
        self.live_hud_frame.grid(row=3, column=0, sticky="ew", pady=(2, 6))
        self.lbl_live_status.configure(text='🎙️ Calibrando ruido... Di "Jarvis" u "Oye Jarvis" para hablarle.')
        self.lbl_live_transcript.configure(text="")
        self.show_toast('Live Talking activo — Di "Jarvis" para hablarle.')

        threading.Thread(target=self._live_talking_loop, daemon=True).start()

    def stop_live_talking(self):
        """Stops the live voice conversation loop and immediately silences voice playback."""
        self.live_talking_active = False
        self.live_turn_busy = False
        self.live_is_capturing = False
        self.live_manual_force_send = False
        self.live_wake_active_until = 0.0
        self.live_force_send_event.clear()
        self.stop_current_speech()
        self.btn_live_talk.configure(
            text="🎙️" if self._compact_ui_mode else "🎙️ Live Talking",
            fg_color="#101827",
            hover_color="#1c2541",
            text_color="#00e5ff",
            border_color="#1b2538"
        )
        self.live_hud_frame.grid_forget()
        self.show_toast("Live Talking detenido.")

    def force_send_live_turn(self):
        """Immediately finalizes and sends the current spoken phrase without waiting for silence."""
        if self.live_talking_active and self.live_is_capturing:
            self.lbl_live_status.configure(text="📨 Procesando y enviando voz ahora...")
            self.live_manual_force_send = True
            self.live_force_send_event.set()
        elif self.chat_input.get().strip():
            self.send_user_message()
        else:
            self.show_toast("Aún no se ha detectado voz para enviar.")

    def _extract_wake_word_command(self, text):
        """
        Checks whether spoken text contains the wake word ('Jarvis' / 'Oye Jarvis' + phonetic variants).
        Returns (has_wake_word, cleaned_utterance_from_wake, command_after_wake).
        """
        if not text:
            return False, "", ""
        import re, unicodedata

        raw = str(text).strip()
        # Normalize accents while keeping original indices 1-to-1 for NFD base chars
        def _strip_accents(s):
            return "".join(ch for ch in unicodedata.normalize("NFD", s) if unicodedata.category(ch) != "Mn")

        norm = _strip_accents(raw).lower()
        # Match optional greeting right before wake word + wake word variants
        wake_regex = re.compile(
            r"(?:(?P<greet>\b(?:oye|hola|hey|ey|ei|ok|okey|a\s+ver|disculpa)\b[\s,.:;¡!]*))?"
            r"(?P<wake>\b(?:j\.?a\.?r\.?v\.?i\.?s\.?|jarvis|jarbis|yarvis|yarbis|harvis|llarvis|charvis|jarvi)\b)"
            r"[\s,.:;¡!¿?-]*",
            re.IGNORECASE
        )
        m = wake_regex.search(norm)
        if not m:
            return False, "", ""

        start_idx = m.start("greet") if m.group("greet") else m.start("wake")
        end_wake_idx = m.end()

        from_wake = raw[start_idx:].strip()
        after_wake = raw[end_wake_idx:].strip(" ,.:;¡!¿?-")

        if from_wake:
            from_wake = from_wake[0].upper() + from_wake[1:] if len(from_wake) > 1 else from_wake.upper()
        return True, from_wake, after_wake

    def _is_wake_bypass_active(self):
        """
        Returns True when Jarvis is actively awaiting an immediate spoken follow-up,
        or when the user disabled the Wake Word requirement in Settings.
        """
        if not self.config.get("wake_word_required", True):
            return True
        if time.time() < getattr(self, "live_wake_active_until", 0.0):
            return True
        if self.jarvis_ai and getattr(self.jarvis_ai, "awaiting_clarification", False):
            return True
        return False

    def _activate_wake_attention_window(self):
        """Responds briefly when user only says 'Jarvis' / 'Oye Jarvis' and opens a 15s command window."""
        self.live_turn_busy = True
        self._cancel_live_user_bubble()
        self.chat_input.delete(0, "end")

        def _ack_worker():
            try:
                ack_text = "¿Sí, señor? Le escucho."
                if self.live_talking_active:
                    self.after(0, lambda: self.lbl_live_status.configure(text="🔊 J.A.R.V.I.S.: ¿Sí, señor?"))
                    self.speak_text_sync(ack_text)
                    time.sleep(0.2)
                self.live_wake_active_until = time.time() + 15.0
                if self.live_talking_active:
                    self.after(0, lambda: self.lbl_live_status.configure(
                        text="🟢 J.A.R.V.I.S. atento (15s) — Diga su orden ahora..."
                    ))
                    self.after(0, lambda: self.lbl_live_transcript.configure(text=""))
            finally:
                self.live_turn_busy = False

        threading.Thread(target=_ack_worker, daemon=True).start()

    def stop_current_speech(self):
        """Immediately interrupts and silences active TTS audio playback."""
        try:
            import ctypes
            winmm = ctypes.windll.winmm
            alias = "jarvis_tts"
            winmm.mciSendStringW(f"stop {alias}", None, 0, None)
            winmm.mciSendStringW(f"close {alias}", None, 0, None)
        except Exception as e:
            logger.error(f"Error stopping TTS audio: {e}")

    def _update_live_hud(self, status, transcript):
        """Helper to update the Live HUD UI safely from background threads."""
        if status is not None:
            self.lbl_live_status.configure(text=status)
        if transcript is not None:
            self.lbl_live_transcript.configure(text=f'"{transcript}"' if transcript else "")

    def _ensure_live_user_bubble(self):
        """Creates an in-progress user chat bubble in real time as speech begins."""
        if self.live_user_bubble is not None:
            return

        bubble_outer = ctk.CTkFrame(self.chat_scroll, fg_color="transparent")
        bubble_outer.pack(fill="x", padx=10, pady=5)

        bubble = ctk.CTkFrame(bubble_outer, fg_color="#1e272e", border_width=1, border_color="#ffb300")
        bubble.pack(side="right", padx=(50, 5))

        lbl_sender = ctk.CTkLabel(
            bubble, 
            text="Usuario  🎙️ (hablando...)", 
            font=("Segoe UI", 11, "bold"), 
            text_color="#ffb300"
        )
        lbl_sender.pack(anchor="w", padx=12, pady=(6, 2))

        lbl_text = ctk.CTkLabel(
            bubble,
            text="...",
            font=("Segoe UI", self.chat_font_size),
            text_color="#ecf0f1",
            justify="left",
            wraplength=self._chat_bubble_wrap
        )
        lbl_text.pack(anchor="w", padx=12, pady=(0, 8))
        self._bubble_text_labels.append(lbl_text)

        self.live_user_bubble = {
            "outer": bubble_outer,
            "bubble": bubble,
            "lbl_sender": lbl_sender,
            "lbl_text": lbl_text,
            "text": ""
        }
        self.after(50, lambda: self.chat_scroll._parent_canvas.yview_moveto(1.0))

    def _update_live_user_bubble(self, text):
        """Streams recognized words directly into the user chat bubble in real time."""
        if not text:
            return
        if self.live_user_bubble is None:
            self._ensure_live_user_bubble()

        self.live_user_bubble["text"] = text
        self.live_user_bubble["lbl_text"].configure(text=text)
        self.lbl_live_status.configure(text=f'🎙️ Hablando: "{text}"')
        self.lbl_live_transcript.configure(text=f'"{text}"')
        self.chat_input.delete(0, "end")
        self.chat_input.insert(0, text)
        self.chat_scroll._parent_canvas.yview_moveto(1.0)

    def _cancel_live_user_bubble(self):
        """Destroys temporary live user bubble if no intelligible words were spoken."""
        if self.live_user_bubble is not None:
            try:
                self.live_user_bubble["outer"].destroy()
            except Exception:
                pass
            self.live_user_bubble = None

    def _finalize_live_turn(self, final_text):
        """
        Finalizes user bubble after conversational pause, queries the AI while deferring actions,
        shows text + speaks response almost simultaneously, and THEN executes queued actions.
        """
        self.live_turn_busy = True
        self.live_is_capturing = False
        if self.live_user_bubble is not None:
            self.live_user_bubble["lbl_sender"].configure(text="Usuario")
            self.live_user_bubble["lbl_text"].configure(text=final_text)
            self.live_user_bubble = None
        else:
            self.add_chat_bubble("Usuario", final_text)

        self.chat_input.delete(0, "end")
        self.lbl_live_status.configure(text="🤖 J.A.R.V.I.S. procesando respuesta...")
        self.lbl_live_transcript.configure(text=f'"{final_text}"')

        def ai_turn_worker():
            provider = self.config.get("ai_provider", "DeepSeek")
            pending_actions = []
            try:
                self._deferred_action_queue = []
                self._defer_actions_mode = True
                try:
                    if self.jarvis_ai:
                        response = self.jarvis_ai.send_message(final_text)
                        if hasattr(self, "chat_history_store") and self.chat_history_store:
                            self.chat_history_store.append_turn("user", final_text)
                            self.chat_history_store.append_turn("assistant", response)
                    else:
                        response = "Señor, no hay un modelo de IA configurado."
                except Exception as e:
                    logger.error(f"Error calling {provider}: {e}")
                    response = f"Lo siento, señor. He experimentado una anomalía en mi núcleo de comunicación ({provider}). Error: {str(e)}"
                finally:
                    self._defer_actions_mode = False
                    pending_actions = list(self._deferred_action_queue)
                    self._deferred_action_queue.clear()

                # Pre-prepare first TTS segment (~0.25s) so text bubble & voice start almost simultaneously!
                if self.live_talking_active:
                    prepared_tts = self._prepare_pipelined_tts(response)
                    self.after(0, lambda r=response: self.add_chat_bubble("J.A.R.V.I.S.", r))
                    self.after(0, lambda: self.lbl_live_status.configure(text="🔊 J.A.R.V.I.S. hablando..."))
                    self._play_pipelined_tts(prepared_tts)
                else:
                    self.after(0, lambda r=response: self.add_chat_bubble("J.A.R.V.I.S.", r))

                # ONLY AFTER responding in text & voice, start executing any queued actions!
                if pending_actions:
                    if self.live_talking_active:
                        self.after(0, lambda: self.lbl_live_status.configure(
                            text="⚡ J.A.R.V.I.S. ejecutando acciones solicitadas..."
                        ))
                    for act_fn in pending_actions:
                        try:
                            act_fn()
                        except Exception as ex_act:
                            logger.error(f"Error executing deferred action: {ex_act}")

                if self.live_talking_active:
                    time.sleep(0.3)
                    if self.live_talking_active and not (hasattr(self, "computer_agent") and self.computer_agent and self.computer_agent.is_running):
                        idle_msg = (
                            "🟢 Esperando su respuesta, señor..."
                            if (self.jarvis_ai and getattr(self.jarvis_ai, "awaiting_clarification", False))
                            else '🎙️ En escucha — Di "Jarvis" u "Oye Jarvis" para hablarme.'
                        )
                        self.after(0, lambda m=idle_msg: self.lbl_live_status.configure(text=m))
                        self.after(0, lambda: self.lbl_live_transcript.configure(text=""))
            finally:
                self.live_turn_busy = False

        threading.Thread(target=ai_turn_worker, daemon=True).start()

    def clean_text_for_speech(self, text):
        """Strips markdown formatting, code blocks and links so TTS sounds natural."""
        import re
        if not text:
            return ""
        # Remove code blocks
        clean = re.sub(r'```[\s\S]*?```', '', text)
        # Remove markdown links [title](url) -> title
        clean = re.sub(r'\[(.*?)\]\(.*?\)', r'\1', clean)
        # Remove formatting markdown symbols (*, _, #, ~, `)
        clean = re.sub(r'[`*_#~>]+', '', clean)
        # Remove redundant whitespace
        return ' '.join(clean.split())

    def _split_speech_chunks(self, clean_txt):
        """Splits speech into natural sentence chunks so the first sentence synthesizes in ~250ms."""
        import re
        if not clean_txt:
            return []
        raw_parts = [p.strip() for p in re.split(r'(?<=[.!?…:;])\s+', clean_txt) if p.strip()]
        if not raw_parts:
            return [clean_txt]
        merged = []
        buf = ""
        for part in raw_parts:
            if not buf:
                buf = part
            elif len(buf) < 22:
                buf = f"{buf} {part}"
            else:
                merged.append(buf)
                buf = part
        if buf:
            merged.append(buf)
        return merged

    def _synthesize_single_mp3(self, text_chunk, out_path):
        """Synthesizes a single text chunk to MP3 with Edge-TTS male neural voice (Jorge) and configured rate."""
        import asyncio, edge_tts
        tts_rate = str(self.config.get("tts_speed", "+0%") or "+0%")
        async def _gen():
            comm = edge_tts.Communicate(text_chunk, "es-MX-JorgeNeural", rate=tts_rate)
            await comm.save(out_path)
        asyncio.run(_gen())

    def _prepare_pipelined_tts(self, text, force_speak=False):
        """
        Synthesizes the first sentence immediately and launches background prefetch for remaining sentences,
        eliminating the gap between text bubble appearance and voice playback.
        """
        import tempfile, queue
        clean_txt = self.clean_text_for_speech(text)
        if not clean_txt or (not self.live_talking_active and not force_speak):
            return {"mode": "none", "clean_txt": clean_txt, "files_q": None, "count": 0}

        chunks = self._split_speech_chunks(clean_txt)
        files_q = queue.Queue()
        ts_tag = f"{os.getpid()}_{int(time.time() * 1000)}"

        first_mp3 = os.path.join(tempfile.gettempdir(), f"jarvis_tts_{ts_tag}_0.mp3")
        try:
            self._synthesize_single_mp3(chunks[0], first_mp3)
            files_q.put(first_mp3)
        except Exception as ex_edge:
            logger.warning(f"Edge-TTS first chunk failed ({ex_edge}), falling back to pyttsx3.")
            return {"mode": "pyttsx3", "clean_txt": clean_txt, "files_q": None, "count": 1}

        if len(chunks) > 1:
            def _prefetch_rest():
                for idx, ch in enumerate(chunks[1:], 1):
                    if not self.live_talking_active and not force_speak:
                        files_q.put(None)
                        return
                    mp3_i = os.path.join(tempfile.gettempdir(), f"jarvis_tts_{ts_tag}_{idx}.mp3")
                    try:
                        self._synthesize_single_mp3(ch, mp3_i)
                        files_q.put(mp3_i)
                    except Exception as ex_i:
                        logger.debug(f"Edge-TTS prefetch chunk {idx} error: {ex_i}")
                        files_q.put(None)
            threading.Thread(target=_prefetch_rest, daemon=True).start()

        return {"mode": "mci_pipeline", "clean_txt": clean_txt, "files_q": files_q, "count": len(chunks)}

    def _play_pipelined_tts(self, prepared, force_speak=False):
        """Plays pre-synthesized & prefetched TTS MP3 chunks sequentially via MCI with instant interruption."""
        if not prepared or prepared.get("mode") == "none":
            return

        if prepared.get("mode") == "pyttsx3":
            if not self.live_talking_active and not force_speak:
                return
            self.is_speaking_tts = True
            try:
                import pyttsx3
                engine = pyttsx3.init()
                engine.setProperty('rate', 165)
                engine.say(prepared.get("clean_txt", ""))
                engine.runAndWait()
            except Exception as ex_p:
                logger.error(f"TTS fallback failed: {ex_p}")
            finally:
                self.is_speaking_tts = False
            return

        import ctypes
        files_q = prepared["files_q"]
        total = prepared["count"]
        winmm = ctypes.windll.winmm
        alias = "jarvis_tts"
        buf = ctypes.create_unicode_buffer(128)
        played_files = []

        self.is_speaking_tts = True
        try:
            for _ in range(total):
                if not self.live_talking_active and not force_speak:
                    break
                try:
                    mp3_path = files_q.get(timeout=12.0)
                except Exception:
                    break
                if not mp3_path:
                    continue
                played_files.append(mp3_path)
                if (not self.live_talking_active and not force_speak) or not os.path.exists(mp3_path):
                    break

                abs_mp3 = os.path.abspath(mp3_path)
                winmm.mciSendStringW(f"close {alias}", None, 0, None)
                winmm.mciSendStringW(f'open "{abs_mp3}" type mpegvideo alias {alias}', None, 0, None)
                winmm.mciSendStringW(f"play {alias}", None, 0, None)

                while self.live_talking_active or force_speak:
                    winmm.mciSendStringW(f"status {alias} mode", buf, 128, None)
                    if buf.value != "playing":
                        break
                    time.sleep(0.03)

                winmm.mciSendStringW(f"stop {alias}", None, 0, None)
                winmm.mciSendStringW(f"close {alias}", None, 0, None)
        except Exception as ex_play:
            logger.error(f"Error playing pipelined TTS via MCI: {ex_play}")
        finally:
            self.is_speaking_tts = False
            # Clean up any generated temp MP3s (including queued ones)
            while not files_q.empty():
                try:
                    rem = files_q.get_nowait()
                    if rem:
                        played_files.append(rem)
                except Exception:
                    break
            for fp in played_files:
                try:
                    if fp and os.path.exists(fp):
                        os.remove(fp)
                except Exception:
                    pass

    def speak_text_sync(self, text):
        """Speaks text aloud using pipelined male Spanish voice (Jorge) with instant interruption."""
        prepared = self._prepare_pipelined_tts(text)
        self._play_pipelined_tts(prepared)

    def _live_talking_loop(self):
        """
        Upgraded Live Talking loop:
        - Spectral Formant & Tonality VAD (200-3800 Hz) + Adaptive Minimum-Statistics Noise Floor
        - Immune to 50/60Hz electrical hum, AC/fan rumble, and laptop microphone broadband hiss
        - 350ms pre-roll ring buffer so initial syllables are never clipped
        - STFT Wiener spectral denoising + 16 kHz wideband resampling + multi-locale Spanish STT (es-MX)
        - Conversational 1.8s silence auto-send + instant manual send support
        """
        import sounddevice as sd
        import numpy as np
        import io, wave, time, queue
        from collections import deque
        import speech_recognition as sr

        # Detect native microphone hardware sample rate
        try:
            dev = sd.query_devices(kind='input')
            fs = int(dev.get('default_samplerate', 44100))
        except Exception:
            fs = 44100

        # Use fixed 50ms blocks (~20 Hz FFT bin resolution) for accurate spectral voice/noise separation
        block_samples = max(512, int(fs * 0.05))
        audio_q = queue.Queue()

        def audio_cb(indata, frames, time_info, status):
            if self.live_talking_active:
                audio_q.put(indata.copy())

        def analyze_voice_chunk(chunk_int16, noise_floor):
            """
            Evaluates whether a 50ms audio chunk contains human speech vs ambient noise.
            Combines Parseval-normalized 200-3800 Hz RMS, non-hum spectral ratio (>=160 Hz),
            Wiener spectral flatness, and spectral crest factor.
            """
            flat_f = chunk_int16.flatten().astype(np.float32)
            n_s = len(flat_f)
            if n_s < 128:
                return False, 0.0
            flat_f -= np.mean(flat_f)
            spec = np.abs(np.fft.rfft(flat_f)) + 1e-6
            freqs = np.fft.rfftfreq(n_s, 1.0 / fs)

            voice_mask = (freqs >= 200) & (freqs <= 3800)
            non_hum_mask = (freqs >= 160)
            if not np.any(voice_mask):
                return False, 0.0

            v_spec = spec[voice_mask]
            nh_spec = spec[non_hum_mask]

            # Parseval-normalized time-domain equivalent RMS in int16 scale [0..32767]
            v_rms = float(np.sqrt(2.0 * np.sum((v_spec / n_s) ** 2)))
            v_energy = float(np.sum(v_spec ** 2))
            nh_energy = float(np.sum(nh_spec ** 2)) + 1e-9
            v_ratio = v_energy / nh_energy

            # Spectral flatness (geom_mean / arith_mean): speech formants are peaky (<0.50), fan hiss is flat (>0.58)
            flatness = float(np.exp(np.mean(np.log(v_spec))) / (np.mean(v_spec) + 1e-9))
            crest = float(np.percentile(v_spec, 95) / (np.mean(v_spec) + 1e-9))

            snr = v_rms / max(noise_floor, 4.5)
            has_tonality = (flatness < 0.52) or (crest > 2.75)
            min_voice_rms = max(7.5, noise_floor * 1.65)
            is_voice = (v_rms > min_voice_rms) and (v_ratio > 0.22) and (
                (snr > 1.75 and has_tonality) or (snr > 3.50 and flatness < 0.64)
            )
            return is_voice, v_rms

        # Measure baseline ambient noise for 0.4s to seed adaptive noise floor
        ambient_frames = []
        try:
            with sd.InputStream(samplerate=fs, blocksize=block_samples, channels=1, dtype='int16', callback=audio_cb):
                sd.sleep(400)
                while not audio_q.empty():
                    ambient_frames.append(audio_q.get())
        except Exception as e:
            logger.error(f"Error initializing microphone stream: {e}")
            self.after(0, lambda: self.show_toast(f"Error de micrófono: {e}"))
            self.after(0, self.stop_live_talking)
            return

        amb_v_rms_list = []
        for af in ambient_frames:
            _, vr = analyze_voice_chunk(af, 15.0)
            if vr > 0:
                amb_v_rms_list.append(vr)

        adaptive_noise_floor = max(4.5, float(np.median(amb_v_rms_list)) if amb_v_rms_list else 8.0)
        logger.info(
            f"Live Talking started -> SR: {fs} Hz, Block: {block_samples}, "
            f"Initial Voice-Band Noise Floor: {adaptive_noise_floor:.2f}"
        )

        recognizer = sr.Recognizer()
        recognizer.energy_threshold = 150
        recognizer.dynamic_energy_threshold = False

        def enhance_speech_audio(raw_int16, sample_rate):
            """
            1. Removes DC offset, <120Hz electrical hum/fan rumble, and >7500Hz hiss
            2. Bandlimited FFT resample to 16000 Hz (optimal wideband rate for Google STT, 3x faster upload)
            3. Vectorized STFT Wiener spectral denoising to attenuate stationary background noise inside speech band
            4. Dynamic peak normalization to 24000 int16
            """
            x = raw_int16.astype(np.float32)
            if len(x) < 512:
                return raw_int16, sample_rate
            try:
                x -= np.mean(x)
                target_fs = 16000
                n_in = len(x)
                spec = np.fft.rfft(x)
                freqs = np.fft.rfftfreq(n_in, 1.0 / sample_rate)

                hp = np.clip((freqs - 70.0) / 70.0, 0.0, 1.0) ** 2
                lp = np.clip((7600.0 - freqs) / 600.0, 0.0, 1.0)
                spec *= (hp * lp)

                if sample_rate != target_fs:
                    n_out = max(512, int(round(n_in * target_fs / sample_rate)))
                    n_bins_out = n_out // 2 + 1
                    spec_out = np.zeros(n_bins_out, dtype=np.complex64)
                    copy_bins = min(len(spec), n_bins_out)
                    spec_out[:copy_bins] = spec[:copy_bins] * (n_out / n_in)
                    y = np.fft.irfft(spec_out, n=n_out)
                else:
                    y = np.fft.irfft(spec, n=n_in)
                    target_fs = sample_rate

                # STFT Wiener spectral subtraction for stationary room/fan noise
                win_len = 512  # 32ms @ 16kHz
                hop = 256      # 16ms hop
                if len(y) >= win_len * 4:
                    pad = win_len
                    y_pad = np.pad(y, (pad, pad), mode='reflect')
                    n_frames = 1 + (len(y_pad) - win_len) // hop
                    idx = np.arange(win_len)[None, :] + hop * np.arange(n_frames)[:, None]
                    frames = y_pad[idx]
                    win = np.hanning(win_len).astype(np.float32)
                    stft = np.fft.rfft(frames * win[None, :], axis=1)
                    mag = np.abs(stft)
                    noise_est = np.percentile(mag, 15, axis=0, keepdims=True)
                    snr_post = (mag ** 2) / (noise_est ** 2 * 2.0 + 1e-6)
                    gain = np.clip(snr_post / (1.0 + snr_post), 0.18, 1.0)
                    frames_out = np.fft.irfft(stft * gain, n=win_len, axis=1) * win[None, :]
                    y_out = np.zeros(len(y_pad), dtype=np.float32)
                    win_sum = np.zeros(len(y_pad), dtype=np.float32)
                    win_sq = win ** 2
                    for i in range(n_frames):
                        s = i * hop
                        y_out[s:s + win_len] += frames_out[i]
                        win_sum[s:s + win_len] += win_sq
                    y = (y_out / np.maximum(win_sum, 1e-6))[pad:pad + len(y)]

                peak = float(np.max(np.abs(y)))
                if peak > 15.0:
                    norm_gain = min(24000.0 / peak, 10.0)
                    y = np.clip(y * norm_gain, -32767.0, 32767.0)
                return y.astype(np.int16), target_fs
            except Exception as ef:
                logger.debug(f"Audio enhancement fallback: {ef}")
                return raw_int16, sample_rate

        def frames_to_audio_record(frames_list):
            raw = np.concatenate(frames_list, axis=0).flatten()
            clean_audio, out_sr = enhance_speech_audio(raw, fs)
            bio = io.BytesIO()
            with wave.open(bio, 'wb') as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(out_sr)
                wf.writeframes(clean_audio.tobytes())
            bio.seek(0)
            with sr.AudioFile(bio) as src:
                return recognizer.record(src)

        from speech_recognition.recognizers.google import recognize_legacy
        https_stt_endpoint = "https://www.google.com/speech-api/v2/recognize"

        def recognize_stt(rec_audio, primary_only=False):
            """
            Multi-locale Spanish Speech-to-Text over HTTPS with confidence ranking and transient retry.
            Uses explicit HTTPS endpoint because SpeechRecognition's default HTTP URL triggers WinError 10054 resets.
            """
            locales = ["es-MX"] if primary_only else ["es-MX", "es-US", "es-ES"]
            for lang in locales:
                for attempt in range(2):
                    try:
                        res = recognize_legacy(
                            recognizer,
                            rec_audio,
                            language=lang,
                            show_all=True,
                            endpoint=https_stt_endpoint,
                        )
                        if isinstance(res, dict) and res.get("alternative"):
                            alts = res["alternative"]
                            best = max(alts, key=lambda a: float(a.get("confidence", 0.0)))
                            txt = str(best.get("transcript", "")).strip()
                            if not txt and alts:
                                txt = str(alts[0].get("transcript", "")).strip()
                            if txt:
                                return txt[0].upper() + txt[1:] if len(txt) > 1 else txt.upper()
                        elif isinstance(res, str) and res.strip():
                            txt = res.strip()
                            return txt[0].upper() + txt[1:] if len(txt) > 1 else txt.upper()
                        break
                    except sr.UnknownValueError:
                        break
                    except (ConnectionResetError, TimeoutError, OSError, sr.RequestError) as net_err:
                        if attempt == 0:
                            time.sleep(0.12)
                            continue
                        logger.warning(f"Google HTTPS STT warning ({lang}): {net_err}")
                        break
                    except Exception as ex:
                        logger.debug(f"STT attempt error ({lang}): {ex}")
                        break
            return ""

        pre_roll = deque(maxlen=7)         # ~350ms pre-speech ring buffer so first syllable is never cut
        rms_window = deque(maxlen=80)      # ~4.0s rolling window for minimum-statistics noise tracking
        speech_frames = []
        speech_sample_count = 0
        is_speaking = False
        speech_start_time = None
        last_speech_time = None
        last_interim_time = 0.0
        current_live_text = ""
        interim_in_progress = False
        voice_streak = 0
        silence_timeout = 1.8              # Natural 1.8s conversational pause
        max_utterance_seconds = 28.0       # Safety guard against endless open turns

        try:
            with sd.InputStream(samplerate=fs, blocksize=block_samples, channels=1, dtype='int16', callback=audio_cb):
                self.after(0, lambda: self.lbl_live_status.configure(
                    text='🎙️ En escucha — Di "Jarvis" u "Oye Jarvis" para hablarme.'
                ))

                while self.live_talking_active:
                    # Pause mic capture while Jarvis is speaking/responding to prevent speaker echo loopback
                    if self.live_turn_busy or self.is_speaking_tts:
                        while not audio_q.empty():
                            try:
                                audio_q.get_nowait()
                            except queue.Empty:
                                break
                        is_speaking = False
                        self.live_is_capturing = False
                        voice_streak = 0
                        speech_frames.clear()
                        speech_sample_count = 0
                        pre_roll.clear()
                        self.live_force_send_event.clear()
                        time.sleep(0.04)
                        continue

                    try:
                        block = audio_q.get(timeout=0.08)
                    except queue.Empty:
                        if is_speaking and self.live_force_send_event.is_set():
                            block = np.zeros((block_samples, 1), dtype=np.int16)
                        else:
                            continue

                    now = time.time()
                    is_voice_chunk, v_rms = analyze_voice_chunk(block, adaptive_noise_floor)
                    if v_rms > 0:
                        rms_window.append(v_rms)

                    force_send_now = self.live_force_send_event.is_set()

                    if is_voice_chunk and not force_send_now:
                        voice_streak += 1
                        if not is_speaking:
                            if voice_streak >= 2:
                                is_speaking = True
                                self.live_is_capturing = True
                                speech_start_time = now
                                last_speech_time = now
                                # Prepend 350ms pre-roll so beginning of first word is intact
                                speech_frames = list(pre_roll) + [block]
                                speech_sample_count = sum(len(b) for b in speech_frames)
                                pre_roll.clear()
                                if self._is_wake_bypass_active():
                                    self.after(0, self._ensure_live_user_bubble)
                                    self.after(0, lambda: self.lbl_live_status.configure(text="🟢 Escuchando su orden..."))
                                else:
                                    self.after(0, lambda: self.lbl_live_status.configure(
                                        text='🎙️ Voz detectada — verificando palabra clave "Jarvis"...'
                                    ))
                            else:
                                pre_roll.append(block)
                        else:
                            last_speech_time = now
                            speech_frames.append(block)
                            speech_sample_count += len(block)

                        # Real-time interim streaming every ~0.9s once >= 0.55s of speech is buffered
                        if (
                            is_speaking
                            and speech_sample_count >= int(fs * 0.55)
                            and (now - last_interim_time > 0.9)
                            and not interim_in_progress
                        ):
                            last_interim_time = now
                            interim_in_progress = True
                            snapshot_frames = list(speech_frames)

                            def do_interim(snap):
                                nonlocal current_live_text, interim_in_progress
                                try:
                                    rec = frames_to_audio_record(snap)
                                    txt = recognize_stt(rec, primary_only=True)
                                    if txt and self.live_talking_active and not self.live_turn_busy:
                                        current_live_text = txt
                                        has_wake, clean_w, _ = self._extract_wake_word_command(txt)
                                        if has_wake:
                                            self.after(0, lambda t=clean_w: self._update_live_user_bubble(t))
                                        elif self._is_wake_bypass_active():
                                            self.after(0, lambda t=txt: self._update_live_user_bubble(t))
                                        else:
                                            short_ig = (txt[:42] + "...") if len(txt) > 42 else txt
                                            self.after(0, lambda s=short_ig: self.lbl_live_status.configure(
                                                text=f'🔇 Sin "Jarvis" (ignorado): "{s}"'
                                            ))
                                except Exception:
                                    pass
                                finally:
                                    interim_in_progress = False

                            threading.Thread(target=do_interim, args=(snapshot_frames,), daemon=True).start()

                    else:
                        voice_streak = 0
                        # Continuously adapt noise floor on non-voice chunks
                        if v_rms > 0 and not force_send_now:
                            adaptive_noise_floor = 0.92 * adaptive_noise_floor + 0.08 * v_rms
                            if len(rms_window) >= 30:
                                min_stat = float(np.percentile(rms_window, 20))
                                adaptive_noise_floor = max(adaptive_noise_floor, min_stat * 0.95)
                            adaptive_noise_floor = min(max(adaptive_noise_floor, 4.5), 600.0)

                        if is_speaking:
                            speech_frames.append(block)
                            speech_sample_count += len(block)
                            silence_duration = now - last_speech_time
                            utterance_age = now - (speech_start_time or now)

                            # Responsive decimal countdown on the HUD (only highlight send if wake word or bypass active)
                            secs_left = max(0.0, silence_timeout - silence_duration)
                            if secs_left > 0 and not force_send_now:
                                has_w_interim, _, _ = self._extract_wake_word_command(current_live_text)
                                if has_w_interim or self._is_wake_bypass_active():
                                    self.after(0, lambda s=secs_left: self.lbl_live_status.configure(
                                        text=f"⏳ Pausa detectada... enviando a J.A.R.V.I.S. en {s:.1f}s"
                                    ))

                            # Auto-evaluate after 1.8s pause, manual 'Enviar ya', or max utterance cap
                            if force_send_now or silence_duration >= silence_timeout or utterance_age >= max_utterance_seconds:
                                manual_override = bool(self.live_manual_force_send)
                                self.live_manual_force_send = False
                                self.live_force_send_event.clear()
                                is_speaking = False
                                self.live_is_capturing = False
                                last_speech_time = None
                                speech_start_time = None
                                final_turn_frames = list(speech_frames)
                                speech_frames.clear()
                                speech_sample_count = 0

                                # Trim trailing silent blocks (keep ~0.35s tail) for faster, cleaner STT
                                if not force_send_now and silence_duration >= silence_timeout:
                                    trim_blocks = max(0, int((silence_timeout - 0.35) / 0.05))
                                    if len(final_turn_frames) > trim_blocks + 6:
                                        final_turn_frames = final_turn_frames[:-trim_blocks]

                                final_text = current_live_text
                                try:
                                    rec_final = frames_to_audio_record(final_turn_frames)
                                    parsed = recognize_stt(rec_final, primary_only=False)
                                    if parsed:
                                        final_text = parsed
                                except Exception as ex:
                                    logger.info(f"Final pass fallback to interim: {ex}")

                                current_live_text = ""
                                if final_text:
                                    has_wake, cleaned_cmd, after_wake = self._extract_wake_word_command(final_text)
                                    if has_wake:
                                        if after_wake:
                                            # Wake word + command in same phrase -> respond!
                                            self.live_wake_active_until = 0.0
                                            self.after(0, lambda t=cleaned_cmd: self._finalize_live_turn(t))
                                        else:
                                            # User said ONLY "Jarvis" / "Oye Jarvis" -> acknowledge & open 15s window!
                                            self.after(0, self._activate_wake_attention_window)
                                    elif self._is_wake_bypass_active() or manual_override:
                                        # Active follow-up window, answering Jarvis's question, or manual 'Enviar ya'
                                        self.live_wake_active_until = 0.0
                                        self.after(0, lambda t=final_text: self._finalize_live_turn(t))
                                    else:
                                        # Spoken phrase did NOT mention Jarvis -> silently ignore!
                                        self.after(0, self._cancel_live_user_bubble)
                                        self.after(0, lambda: self.lbl_live_status.configure(
                                            text='🎙️ En escucha — Di "Jarvis" u "Oye Jarvis" para hablarme.'
                                        ))
                                        self.after(0, lambda: self.lbl_live_transcript.configure(text=""))
                                else:
                                    self.after(0, self._cancel_live_user_bubble)
                                    self.after(0, lambda: self.lbl_live_status.configure(
                                        text='🎙️ En escucha — Di "Jarvis" u "Oye Jarvis" para hablarme.'
                                    ))
                        else:
                            self.live_force_send_event.clear()
                            pre_roll.append(block)

                    # Also check max utterance cap even during sustained audio
                    if is_speaking and speech_start_time and (now - speech_start_time >= max_utterance_seconds):
                        self.live_force_send_event.set()

        except Exception as e:
            logger.error(f"Live Talking loop exception: {e}")
            if self.live_talking_active:
                self.after(0, lambda: self.show_toast(f"Error en Live Talking: {e}"))
                self.after(0, self.stop_live_talking)

    def open_image_picker(self):
        """Allows user to select an image from disk to attach to the chat message."""
        from tkinter import filedialog
        file_path = filedialog.askopenfilename(
            title="Seleccionar imagen para J.A.R.V.I.S.",
            filetypes=[
                ("Archivos de imagen", "*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.gif"),
                ("Todos los archivos", "*.*")
            ]
        )
        if file_path:
            self.attached_image_path = file_path
            size_kb = os.path.getsize(file_path) // 1024
            self.lbl_attach_name.configure(text=f"{os.path.basename(file_path)} ({size_kb} KB)")
            self.attach_preview_frame.grid(row=4, column=0, sticky="ew", pady=(2, 4))
            self.show_toast("Imagen adjuntada")

    def remove_attached_image(self):
        """Removes the currently attached image from the draft."""
        self.attached_image_path = None
        self.attach_preview_frame.grid_forget()

    def open_image_viewer(self, filepath):
        """Opens an image in the system's default viewer."""
        try:
            if filepath and os.path.exists(filepath):
                os.startfile(filepath)
        except Exception as e:
            logger.error(f"Error opening image in viewer: {e}")

    def add_chat_bubble(self, sender, text, image_path=None):
        """Adds a beautiful chat bubble aligned based on the sender, with optional image thumbnail."""
        align = "w" if sender == "J.A.R.V.I.S." else "e"
        bg_col = "#0d1b2a" if sender == "J.A.R.V.I.S." else "#1e272e"
        border_col = "#00e5ff" if sender == "J.A.R.V.I.S." else "#ffb300"
        text_col = "#00e5ff" if sender == "J.A.R.V.I.S." else "#ffb300"
        
        bubble_outer = ctk.CTkFrame(self.chat_scroll, fg_color="transparent")
        bubble_outer.pack(fill="x", padx=10, pady=5)
        
        bubble = ctk.CTkFrame(bubble_outer, fg_color=bg_col, border_width=1, border_color=border_col)
        bubble.pack(side="left" if sender == "J.A.R.V.I.S." else "right", padx=(5, 50) if sender == "J.A.R.V.I.S." else (50, 5))
        
        # Name tag
        lbl_sender = ctk.CTkLabel(bubble, text=sender, font=("Segoe UI", 11, "bold"), text_color=text_col)
        lbl_sender.pack(anchor="w", padx=12, pady=(6, 2))
        
        # Display image thumbnail if present
        if image_path and os.path.exists(image_path):
            try:
                from PIL import Image
                pil_img = Image.open(image_path)
                orig_w, orig_h = pil_img.size
                max_w, max_h = 300, 240
                scale = min(max_w / orig_w, max_h / orig_h, 1.0)
                thumb_w = max(1, int(orig_w * scale))
                thumb_h = max(1, int(orig_h * scale))
                
                ctk_img = ctk.CTkImage(light_image=pil_img, dark_image=pil_img, size=(thumb_w, thumb_h))
                img_container = ctk.CTkFrame(bubble, fg_color="#050a14", corner_radius=6, border_width=1, border_color="#1c2541")
                img_container.pack(anchor="w", padx=12, pady=(2, 4))
                
                lbl_img = ctk.CTkLabel(img_container, image=ctk_img, text="", cursor="hand2")
                lbl_img.image = ctk_img  # Keep reference
                lbl_img.pack(padx=3, pady=3)
                lbl_img.bind("<Button-1>", lambda e, p=image_path: self.open_image_viewer(p))
                
                lbl_hint = ctk.CTkLabel(
                    bubble, 
                    text=f"🔍 {os.path.basename(image_path)} (clic para abrir)", 
                    font=("Consolas", 9), 
                    text_color="#00e5ff" if sender == "J.A.R.V.I.S." else "#ffb300",
                    cursor="hand2"
                )
                lbl_hint.pack(anchor="w", padx=12, pady=(0, 4))
                lbl_hint.bind("<Button-1>", lambda e, p=image_path: self.open_image_viewer(p))
            except Exception as ex:
                logger.error(f"Error rendering image in bubble: {ex}")

        # Rich Markdown text widget (renders **bold**, *italic*, `code`, headings, lists, links cleanly)
        if text:
            fg_txt = "#e8f1f8" if sender == "J.A.R.V.I.S." else "#ecf0f1"
            lbl_text = MarkdownBubbleText(
                bubble,
                markdown_text=text,
                pt_size=self.chat_font_size,
                wrap_px=self._chat_bubble_wrap,
                bg_color=bg_col,
                fg_color=fg_txt,
                accent_color=text_col,
                scroll_canvas=getattr(self.chat_scroll, "_parent_canvas", None),
                on_double_click=lambda e, t=text: self.copy_to_clipboard(t),
            )
            lbl_text.pack(anchor="w", padx=12, pady=(2, 8))
            self._bubble_text_labels.append(lbl_text)

            # Double click on bubble frame also copies text
            bubble.bind("<Double-1>", lambda e, t=text: self.copy_to_clipboard(t))
        else:
            bubble.pack_configure(pady=(0, 4))
        
        # Scroll to bottom
        self.after(50, lambda: self.chat_scroll._parent_canvas.yview_moveto(1.0))

    def clear_conversation_history(self):
        """Clears active conversation bubbles and chat_history.json while preserving permanent user memory."""
        if hasattr(self, "chat_history_store") and self.chat_history_store:
            self.chat_history_store.clear()
        if self.jarvis_ai and hasattr(self.jarvis_ai, "reset_chat"):
            self.jarvis_ai.reset_chat()
        if hasattr(self, "chat_scroll"):
            for w in self.chat_scroll.winfo_children():
                w.destroy()
        self._bubble_text_labels = []
        self.live_user_bubble = None
        self.add_chat_bubble("J.A.R.V.I.S.", "Historial de conversación limpiado, **Señor**. Tu memoria permanente sigue intacta. ¿En qué puedo asistirle?")
        self.show_toast("Conversación reiniciada")

    def copy_to_clipboard(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)
        # Visual hint
        self.show_toast("Texto copiado al portapapeles")

    def show_toast(self, text):
        toast = ctk.CTkToplevel(self)
        toast.geometry("250x40")
        toast.overrideredirect(True)
        toast.configure(fg_color="#0a0f1d")
        
        # Center toast
        x = self.winfo_x() + (self.winfo_width() - 250) // 2
        y = self.winfo_y() + self.winfo_height() - 100
        toast.geometry(f"+{x}+{y}")
        
        lbl = ctk.CTkLabel(toast, text=text, font=("Segoe UI", 12, "bold"), text_color="#00e5ff")
        lbl.pack(expand=True)
        
        # Fade out
        self.after(1500, toast.destroy)

    def _send_windows_native_toast(self, title, message):
        """Dispatches a native Windows 10/11 OS Toast Notification via WinRT in a hidden background process."""
        if os.name != "nt":
            return
        import subprocess
        ps_script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
            "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
            "$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
            "$textNodes = $template.GetElementsByTagName('text'); "
            "$textNodes.Item(0).AppendChild($template.CreateTextNode($env:JARVIS_TOAST_TITLE)) | Out-Null; "
            "$textNodes.Item(1).AppendChild($template.CreateTextNode($env:JARVIS_TOAST_BODY)) | Out-Null; "
            "$toast = [Windows.UI.Notifications.ToastNotification]::new($template); "
            "$appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'; "
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)"
        )
        env = os.environ.copy()
        env["JARVIS_TOAST_TITLE"] = str(title)[:100]
        env["JARVIS_TOAST_BODY"] = str(message)[:220]
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script],
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=8,
                check=False
            )
        except Exception as ex:
            logger.debug(f"Native Windows toast skipped: {ex}")

    def _show_completion_banner(self, title, message, level="success"):
        """Displays a sleek topmost Stark notification card in the top-right corner of the screen."""
        try:
            accent_map = {
                "success": "#2ed573",
                "warning": "#ffa502",
                "error": "#ff4757",
                "info": "#00e5ff",
            }
            border_col = accent_map.get(level, "#00e5ff")
            short_msg = str(message).strip()
            if len(short_msg) > 150:
                short_msg = short_msg[:147] + "..."

            banner = ctk.CTkToplevel(self)
            banner.overrideredirect(True)
            banner.attributes("-topmost", True)
            banner.configure(fg_color="#071526")

            w, h = 370, 92
            sw = self.winfo_screenwidth()
            x = max(20, sw - w - 24)
            y = 28
            banner.geometry(f"{w}x{h}+{x}+{y}")

            card = ctk.CTkFrame(
                banner,
                fg_color="#071526",
                border_width=2,
                border_color=border_col,
                corner_radius=10
            )
            card.pack(fill="both", expand=True)

            hdr = ctk.CTkFrame(card, fg_color="transparent")
            hdr.pack(fill="x", padx=12, pady=(8, 2))

            lbl_title = ctk.CTkLabel(
                hdr,
                text=title,
                font=("Segoe UI", 12, "bold"),
                text_color=border_col,
                anchor="w"
            )
            lbl_title.pack(side="left", fill="x", expand=True)

            def _dismiss():
                try:
                    if banner.winfo_exists():
                        banner.destroy()
                except Exception:
                    pass

            btn_close = ctk.CTkButton(
                hdr,
                text="✕",
                width=22,
                height=20,
                corner_radius=6,
                fg_color="transparent",
                hover_color="#1b2538",
                text_color="#a5b1c2",
                font=("Segoe UI", 11, "bold"),
                command=_dismiss
            )
            btn_close.pack(side="right")

            lbl_body = ctk.CTkLabel(
                card,
                text=short_msg,
                font=("Segoe UI", 11),
                text_color="#ecf0f1",
                justify="left",
                anchor="w",
                wraplength=340
            )
            lbl_body.pack(fill="x", padx=12, pady=(0, 8))

            self.after(5500, _dismiss)
        except Exception as ex:
            logger.debug(f"Error showing Stark completion banner: {ex}")

    def notify_task_completion(self, title, message, level="success"):
        """Sends both a native Windows desktop notification and an on-screen Stark HUD banner."""
        if not self.config.get("desktop_notifications", True):
            return
        threading.Thread(
            target=self._send_windows_native_toast,
            args=(title, message),
            daemon=True
        ).start()
        self.after(0, lambda: self._show_completion_banner(title, message, level=level))

    def _watch_script_process(self, proc, app_display_name):
        """Monitors an authorized background script and notifies the user as soon as it finishes."""
        def _watcher():
            try:
                rc = proc.wait()
                if rc == 0:
                    self.console_log(f"Nueva aplicación/script finalizado con éxito: '{app_display_name}'")
                    self.notify_task_completion(
                        "✅ J.A.R.V.I.S. — Script Finalizado",
                        f"El script '{app_display_name}' terminó de ejecutarse correctamente.",
                        level="success"
                    )
                else:
                    self.console_log(f"Advertencia: El script '{app_display_name}' finalizó con código {rc}.")
                    self.notify_task_completion(
                        "⚠️ J.A.R.V.I.S. — Script Finalizado",
                        f"El script '{app_display_name}' terminó con código de salida {rc}.",
                        level="warning"
                    )
            except Exception as ex:
                logger.debug(f"Script watcher error for {app_display_name}: {ex}")

        threading.Thread(target=_watcher, daemon=True).start()

    def send_suggestion(self, text):
        self.chat_input.delete(0, "end")
        self.chat_input.insert(0, text)
        self.send_user_message()

    def send_user_message(self):
        # If user presses Enter or clicks ENVIAR while speaking in Live Talking, flush the full spoken audio turn
        if self.live_talking_active and self.live_is_capturing and not self.attached_image_path:
            self.force_send_live_turn()
            return

        message = self.chat_input.get().strip()
        image_to_send = self.attached_image_path
        
        if not message and not image_to_send:
            return
            
        self.chat_input.delete(0, "end")
        self.remove_attached_image()
        
        if image_to_send:
            self.last_image_path = image_to_send

        if self.live_user_bubble is not None:
            self._cancel_live_user_bubble()
            
        self.add_chat_bubble("Usuario", message, image_path=image_to_send)
        
        if not self.jarvis_ai:
            provider = self.config.get("ai_provider", "DeepSeek")
            self.add_chat_bubble(
                "J.A.R.V.I.S.", 
                f"Señor, no puedo procesar su solicitud. La clave de API de {provider} no está configurada. "
                "Por favor, diríjase a la pestaña de Configuración para ingresarla."
            )
            return
            
        # UI Feedback during processing
        self.btn_send.configure(state="disabled", text="PENSANDO...")
        
        # Run API request in background thread
        threading.Thread(
            target=self.process_ai_response, 
            args=(message, image_to_send), 
            daemon=True
        ).start()

    def process_ai_response(self, message, image_path=None):
        provider = self.config.get("ai_provider", "DeepSeek")
        pending_actions = []
        try:
            if self.live_talking_active:
                self._deferred_action_queue = []
                self._defer_actions_mode = True
            try:
                self._turn_image_path = image_path
                response = self.jarvis_ai.send_message(message, image_path=image_path)
                if hasattr(self, "chat_history_store") and self.chat_history_store:
                    self.chat_history_store.append_turn("user", message, image_path=image_path)
                    self.chat_history_store.append_turn("assistant", response)
            finally:
                self._turn_image_path = None
                if self._defer_actions_mode:
                    self._defer_actions_mode = False
                    pending_actions = list(self._deferred_action_queue)
                    self._deferred_action_queue.clear()

            if self.live_talking_active:
                prepared_tts = self._prepare_pipelined_tts(response)
                self.after(0, lambda r=response: self.add_chat_bubble("J.A.R.V.I.S.", r))
                self._play_pipelined_tts(prepared_tts)
            else:
                self.after(0, lambda: self.add_chat_bubble("J.A.R.V.I.S.", response))

            for act_fn in pending_actions:
                try:
                    act_fn()
                except Exception as ex_act:
                    logger.error(f"Error running deferred action: {ex_act}")
        except Exception as e:
            logger.error(f"Error calling {provider}: {e}")
            self.after(0, lambda: self.add_chat_bubble(
                "J.A.R.V.I.S.", 
                f"Lo siento, señor. He experimentado una anomalía en mi núcleo de comunicación ({provider}). Error: {str(e)}"
            ))
        finally:
            if not (hasattr(self, 'computer_agent') and self.computer_agent and self.computer_agent.is_running):
                self.after(0, lambda: self.btn_send.configure(state="normal", text="ENVIAR"))

    def abort_computer_control(self):
        """Emergency stop abort method triggered by button or Esc."""
        if hasattr(self, 'computer_agent') and self.computer_agent and self.computer_agent.is_running:
            self.console_log("🛑 Solicitud de detención manual del control del sistema (Kill Switch).")
            self.computer_agent.abort()

    def ask_risk_confirmation(self, risk_description):
        """Prompts the user on the UI thread to approve high-risk actions."""
        res = [False]
        evt = threading.Event()
        
        def show_dialog():
            ans = messagebox.askyesno(
                "Confirmación de Seguridad Stark",
                f"⚠️ J.A.R.V.I.S. ha detectado una acción potencialmente de riesgo:\n\n"
                f"{risk_description}\n\n"
                f"¿Autoriza al sistema a ejecutar esta acción?",
                icon="warning"
            )
            res[0] = ans
            evt.set()
            
        self.after(0, show_dialog)
        evt.wait(timeout=30)
        return res[0]

    def trigger_computer_control(self, task_description, target_app=""):
        """Initiates autonomous computer use by the ComputerAgent, enforcing app authorization."""
        if hasattr(self, 'computer_agent') and self.computer_agent and self.computer_agent.is_running:
            self.console_log("Advertencia: Ya existe una tarea de control en ejecución.")
            return "Ya hay una tarea de control en progreso, señor."

        # Auto-infer authorized target_app from task_description if omitted by the LLM
        if not target_app:
            target_app = self._infer_target_app_from_task(task_description)

        # Security Check: If a target app is specified, it MUST be authorized in apps
        if target_app:
            allowed, app_obj = self.is_app_allowed(target_app)
            if not allowed:
                denial_msg = (
                    f"Acceso denegado: Por protocolos de seguridad de Stark Industries, no tengo permitido abrir ni controlar '{target_app}'. "
                    "El programa no se encuentra registrado en la Central de Aplicaciones autorizadas. "
                    "Para poder utilizarlo, debe registrarlo primero en la pestaña de Apps."
                )
                self.console_log(f"🛑 [SEGURIDAD]: {denial_msg}")
                if not self._defer_actions_mode:
                    self.after(0, lambda: self.add_chat_bubble("J.A.R.V.I.S.", denial_msg))
                    if self.live_talking_active:
                        threading.Thread(target=lambda: self.speak_text_sync(denial_msg), daemon=True).start()
                return denial_msg

        def _launch_control_sequence():
            self.console_log(f"Iniciando control autónomo de computadora: '{task_description}'")

            # 1. UI Status updates to working with Kill Switch
            def set_working_ui():
                self.btn_send.configure(
                    text="🛑 DETENER (ESC)",
                    fg_color="#ff4757",
                    hover_color="#ff6b81",
                    text_color="#ffffff",
                    state="normal",
                    command=self.abort_computer_control
                )
                self.chat_input.configure(
                    placeholder_text="🤖 J.A.R.V.I.S. está controlando la pantalla... Presione 'Esc' o el botón rojo para cancelar."
                )
            self.after(0, set_working_ui)

            # 2. If target app is specified and authorized, check if already open & bring window to front (or launch once)
            if target_app:
                self.console_log(f"Verificando si '{target_app}' ya se encuentra abierto...")
                try:
                    open_res = self.open_app_by_name(target_app, notify=False, reuse_existing=True, allow_defer=False)
                    if "ya estaba abierto" in open_res or "aplicación nativa" in open_res:
                        time.sleep(0.55)
                    else:
                        # Wait briefly for newly launched app window to appear, then bring it to front
                        allowed_chk, app_meta = self.is_app_allowed(target_app)
                        for _ in range(8):
                            time.sleep(0.35)
                            if allowed_chk and app_meta:
                                focused, _ = self.focus_existing_app_window(app_meta, target_app)
                                if focused:
                                    break
                except Exception as e:
                    self.console_log(f"Nota al abrir/enfocar app objetivo: {e}")

            # 3. Finish callback
            def on_finish(final_summary, was_cancelled):
                def restore_ui():
                    self.btn_send.configure(
                        text="ENVIAR",
                        fg_color="#00a8ff",
                        hover_color="#00c0ff",
                        text_color="#ffffff",
                        state="normal",
                        command=self.send_user_message
                    )
                    self.chat_input.configure(
                        placeholder_text="Ingrese comando o active Live Talking para hablar en vivo..."
                    )
                    if was_cancelled:
                        abort_msg = "Operación cancelada por parada de emergencia (tecla Esc), señor."
                        self._record_async_jarvis_message(abort_msg)
                        self.add_chat_bubble("J.A.R.V.I.S.", abort_msg)
                        self.notify_task_completion(
                            "🛑 J.A.R.V.I.S. — Tarea Detenida",
                            "La operación autónoma fue cancelada por parada de emergencia (Esc).",
                            level="warning"
                        )
                        if self.live_talking_active:
                            self.lbl_live_status.configure(text="🔊 J.A.R.V.I.S. hablando...")
                            def _spk_abort():
                                self.speak_text_sync(abort_msg)
                                if self.live_talking_active:
                                    self.after(0, lambda: self.lbl_live_status.configure(
                                        text="🎙️ Escuchando (Filtro de Ruido Activo)... Hable con naturalidad."
                                    ))
                            threading.Thread(target=_spk_abort, daemon=True).start()
                    else:
                        completion_msg = f"He terminado la tarea, señor. {final_summary}"
                        self._record_async_jarvis_message(completion_msg)
                        self.add_chat_bubble("J.A.R.V.I.S.", completion_msg)
                        self.notify_task_completion(
                            "✅ J.A.R.V.I.S. — Tarea Finalizada",
                            final_summary or "La operación solicitada ha concluido con éxito.",
                            level="success"
                        )
                        if self.live_talking_active:
                            self.lbl_live_status.configure(text="🔊 J.A.R.V.I.S. hablando...")
                            def _spk_done():
                                self.speak_text_sync(completion_msg)
                                if self.live_talking_active:
                                    self.after(0, lambda: self.lbl_live_status.configure(
                                        text="🎙️ Escuchando (Filtro de Ruido Activo)... Hable con naturalidad."
                                    ))
                            threading.Thread(target=_spk_done, daemon=True).start()

                self.after(0, restore_ui)

            # 4. Launch agent in background thread
            def run_agent():
                if not hasattr(self, 'computer_agent') or not self.computer_agent:
                    self.computer_agent = ComputerAgent(
                        config=self.config,
                        console_log_callback=self.console_log,
                        confirmation_callback=self.ask_risk_confirmation,
                        open_app_callback=lambda app_name: self.open_app_by_name(app_name, notify=False, reuse_existing=True, allow_defer=False)
                    )
                self.computer_agent.run_task(
                    task_description=task_description,
                    target_app=target_app,
                    max_steps=20,
                    on_finish_callback=on_finish
                )

            threading.Thread(target=run_agent, daemon=True).start()

        # In Live Talking mode, queue execution so Jarvis responds in text & voice FIRST, then starts acting!
        if self._defer_actions_mode:
            self._deferred_action_queue.append(_launch_control_sequence)
            return (
                "Tarea autorizada y en cola lista para iniciar en cuanto termines de responderle al usuario. "
                "Responde con una confirmación breve (1 oración corta, ej. 'Enseguida, jefe. Trabajando en ello.')."
            )

        _launch_control_sequence()
        return "Control de computadora iniciado con éxito. Informa al usuario inmediatamente que estás trabajando en ello."

    def trigger_image_generation(self, prompt):
        """Generates an AI image using Pollinations API and saves it locally in images/."""
        import urllib.parse
        import time
        logger.info(f"Generating image with prompt: {prompt}")
        
        encoded_prompt = urllib.parse.quote(prompt.strip())
        gen_url = f"https://image.pollinations.ai/prompt/{encoded_prompt}?width=768&height=768&nologo=true"
        
        try:
            resp = requests.get(gen_url, timeout=45)
            if resp.status_code != 200:
                raise Exception(f"Error HTTP {resp.status_code} al generar imagen con Pollinations API.")
                
            os.makedirs(self.images_dir, exist_ok=True)
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            filename = f"jarvis_gen_{timestamp}.png"
            filepath = os.path.join(self.images_dir, filename)
            
            with open(filepath, "wb") as f_out:
                f_out.write(resp.content)
                
            self.last_image_path = filepath
            
            # Display generated image directly in the chat bubble
            self.after(0, lambda: self.add_chat_bubble(
                "J.A.R.V.I.S.", 
                f"He generado la imagen correspondiente a su descripción: '{prompt}'", 
                image_path=filepath
            ))
            
            return f"Éxito: Imagen generada correctamente y guardada en '{filepath}'. Ya ha sido mostrada en el chat."
        except Exception as e:
            err = f"Fallo en la generación de imagen: {str(e)}"
            logger.error(err)
            return f"Error: {err}"

    def trigger_tripo3d_generation(self, image_path=None, model_name=None):
        """Generates a 3D model (.glb) via Tripo3D API and opens it in Blender/3D editor if configured, or saves to models/."""
        # 1. Resolve image
        ref_image = image_path
        if not ref_image or not os.path.exists(ref_image):
            if self.last_image_path and os.path.exists(self.last_image_path):
                ref_image = self.last_image_path
            elif self.attached_image_path and os.path.exists(self.attached_image_path):
                ref_image = self.attached_image_path
                
        if not ref_image or not os.path.exists(ref_image):
            return "Error: No se encontró ninguna imagen de referencia para generar el modelo 3D. Por favor adjunte una imagen en el chat usando el botón '📷 Adjuntar' o pida primero a Jarvis que genere una imagen."
            
        # 2. Check Tripo3D API key
        api_key = self.config.get("tripo_api_key", "").strip()
        if not api_key:
            return "Error: La clave de API de Tripo3D no está configurada. Por favor acceda a la pestaña de Configuración o a la aplicación Image-to-model e ingrese su API Key de Tripo3D."
            
        # 3. Model name
        import re, time
        if not model_name or str(model_name).lower().strip() in ("none", "", "modelo", "3d", "default"):
            proj_name = f"modelo_3d_{time.strftime('%Y%m%d_%H%M%S')}"
        else:
            proj_name = re.sub(r'[^a-zA-Z0-9_\-]', '_', str(model_name).strip())
            if proj_name.lower().endswith(".glb"):
                proj_name = proj_name[:-4]
            if not proj_name:
                proj_name = f"modelo_3d_{time.strftime('%Y%m%d_%H%M%S')}"
                
        # 4. Tripo3D Generation
        logger.info(f"Triggering Tripo3D generation for '{proj_name}' using image '{ref_image}'")
        try:
            # Upload file
            headers = {"Authorization": f"Bearer {api_key}"}
            with open(ref_image, "rb") as f_img:
                files = {"file": (os.path.basename(ref_image), f_img, "image/png")}
                up_resp = requests.post("https://openapi.tripo3d.ai/v3/files", headers=headers, files=files, timeout=60)
                
            if up_resp.status_code != 200:
                raise Exception(f"Error de servidor al subir archivo ({up_resp.status_code}): {up_resp.text}")
                
            up_json = up_resp.json()
            if up_json.get("code") != 0:
                raise Exception(f"Error Tripo API upload: {up_json.get('message', 'Desconocido')}")
                
            file_token = up_json.get("data", {}).get("file_token")
            if not file_token:
                raise Exception("No se recibió el token de archivo (file_token) de Tripo3D.")
                
            # Submit generation task
            ext = os.path.splitext(ref_image)[1][1:].lower()
            if ext not in ("png", "jpg", "jpeg", "webp"):
                ext = "png"
            if ext == "jpeg":
                ext = "jpg"
                
            headers_json = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json"
            }
            payload = {
                "file": {"type": ext, "file_token": file_token},
                "model": "v3.0-20250812"
            }
            task_resp = requests.post(
                "https://openapi.tripo3d.ai/v3/generation/image-to-model",
                headers=headers_json,
                json=payload,
                timeout=30
            )
            if task_resp.status_code != 200:
                raise Exception(f"Error al iniciar tarea en Tripo3D ({task_resp.status_code}): {task_resp.text}")
                
            task_json = task_resp.json()
            if task_json.get("code") != 0:
                raise Exception(f"Error Tripo API task: {task_json.get('message', 'Desconocido')}")
                
            task_id = task_json.get("data", {}).get("task_id")
            if not task_id:
                raise Exception("No se recibió el task_id de Tripo3D.")
                
            # Polling task status
            model_url = None
            max_poll_time = 180  # 3 minutes timeout
            start_poll = time.time()
            while time.time() - start_poll < max_poll_time:
                time.sleep(3)
                check_resp = requests.get(f"https://openapi.tripo3d.ai/v3/tasks/{task_id}", headers=headers, timeout=20)
                if check_resp.status_code != 200:
                    continue
                check_json = check_resp.json()
                if check_json.get("code") != 0:
                    raise Exception(f"Error de polling Tripo3D: {check_json.get('message')}")
                    
                task_data = check_json.get("data", {})
                status = task_data.get("status")
                
                if status == "success":
                    model_url = task_data.get("output", {}).get("model_url")
                    break
                elif status in ("failed", "cancelled", "banned"):
                    raise Exception(f"La generación 3D en Tripo3D finalizó con estado: {status}.")
                    
            if not model_url:
                raise Exception("Tiempo de espera agotado o URL de descarga del modelo no disponible.")
                
            # Download GLB
            dl_resp = requests.get(model_url, timeout=120)
            if dl_resp.status_code != 200:
                raise Exception(f"Error al descargar archivo GLB: HTTP {dl_resp.status_code}")
                
            folder_clean = re.sub(r'[<>:"/\\|?*]+', "", str(model_name or proj_name).strip()).strip(" ._") or proj_name
            model_subdir = os.path.join(self.models_dir, folder_clean)
            os.makedirs(model_subdir, exist_ok=True)
            save_path = os.path.join(model_subdir, f"{proj_name}.glb")
            with open(save_path, "wb") as f_out:
                f_out.write(dl_resp.content)
                
            logger.info(f"3D Model successfully saved to {save_path}")

            # 5. Check 3D Editor in apps
            editor_app = None
            editor_exec = None
            apps = self.config.get("apps", [])
            for app in apps:
                app_name_lower = app.get("name", "").lower()
                app_id_lower = app.get("id", "").lower()
                app_path = app.get("path", "").strip()
                
                if any(k in app_name_lower for k in ["blender", "3d", "maya", "3ds", "cinema 4d", "zbrush"]) or \
                   any(k in app_id_lower for k in ["blender", "3d", "maya"]):
                    if app_path and os.path.exists(app_path):
                        editor_app = app
                        editor_exec = app_path
                        break
                    else:
                        import shutil
                        resolved = shutil.which("blender") if "blender" in app_name_lower else shutil.which(app_name_lower)
                        if resolved:
                            editor_app = app
                            editor_exec = resolved
                            break
                        elif app_name_lower == "blender":
                            for candidate in [
                                r"C:\Program Files\Blender Foundation\Blender 4.2\blender.exe",
                                r"C:\Program Files\Blender Foundation\Blender 4.1\blender.exe",
                                r"C:\Program Files\Blender Foundation\Blender 4.0\blender.exe",
                                r"C:\Program Files\Blender Foundation\Blender 3.6\blender.exe",
                                r"C:\Program Files\Blender Foundation\Blender\blender.exe",
                            ]:
                                if os.path.exists(candidate):
                                    editor_app = app
                                    editor_exec = candidate
                                    break
                            if editor_exec:
                                break

            if editor_app and editor_exec:
                import subprocess
                try:
                    subprocess.Popen([editor_exec, os.path.abspath(save_path)], creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0)
                    editor_title = editor_app.get("name", "el editor de modelos 3D")
                    self.notify_task_completion(
                        "✅ J.A.R.V.I.S. — Modelo 3D Listo",
                        f"'{proj_name}.glb' generado y abierto en {editor_title}.",
                        level="success"
                    )
                    return f"Éxito: El modelo 3D '{proj_name}.glb' ha sido generado exitosamente mediante Tripo3D y guardado en '{save_path}'. Se ha abierto automáticamente en {editor_title}."
                except Exception as ex_open:
                    self.notify_task_completion(
                        "⚠️ J.A.R.V.I.S. — Modelo 3D Guardado",
                        f"'{proj_name}.glb' generado, pero no se pudo abrir {editor_app.get('name')}.",
                        level="warning"
                    )
                    return f"Éxito: El modelo 3D '{proj_name}.glb' se generó exitosamente y se guardó en '{save_path}', pero ocurrió un error al intentar abrirlo en {editor_app.get('name')}: {ex_open}"
            else:
                self.notify_task_completion(
                    "✅ J.A.R.V.I.S. — Modelo 3D Generado",
                    f"'{proj_name}.glb' se ha guardado en la carpeta models/.",
                    level="success"
                )
                return f"Éxito: El modelo 3D '{proj_name}.glb' ha sido generado exitosamente mediante Tripo3D y guardado en la carpeta '{os.path.abspath(self.models_dir)}'. No hay un editor de modelos 3D configurado en la lista de aplicaciones para abrirlo automáticamente."
                
        except Exception as e:
            err = f"Error en la generación de modelo 3D con Tripo3D: {str(e)}"
            logger.error(err)
            return err

    # ==========================================
    # VIEW: APPS
    # ==========================================
    def create_apps_view(self):
        """Creates the Apps view showing registered programs with open button and an add app button."""
        frame = ctk.CTkFrame(self.views_container, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=0) # Header
        frame.grid_rowconfigure(1, weight=1) # Apps Scroll list
        frame.grid_rowconfigure(2, weight=0) # Bottom Actions (Add app)
        
        # Header
        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 15))
        
        title = ctk.CTkLabel(header, text="CENTRAL DE APLICACIONES", font=("Segoe UI", 18, "bold"), text_color="#00e5ff")
        title.pack(anchor="w")
        subtitle = ctk.CTkLabel(header, text="Gestione APIs, Apps nativas y Programas externos. Reordene con ▲ / ▼ o arrastrando ☰.", font=("Segoe UI", 11), text_color="#747d8c")
        subtitle.pack(anchor="w")
        
        # Apps Scroll list container
        self.apps_list_container = ctk.CTkFrame(frame, fg_color="#080c16", border_width=1, border_color="#1b2538")
        self.apps_list_container.grid(row=1, column=0, sticky="nsew", pady=(0, 15))
        self.apps_list_container.grid_columnconfigure(0, weight=1)
        self.apps_list_container.grid_rowconfigure(0, weight=1)
        
        self.apps_scroll = ctk.CTkScrollableFrame(self.apps_list_container, fg_color="transparent")
        self.apps_scroll.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)
        
        # Bottom controls
        actions_f = ctk.CTkFrame(frame, fg_color="transparent")
        actions_f.grid(row=2, column=0, sticky="ew")
        
        self.btn_add_app = ctk.CTkButton(
            actions_f, 
            text="+ Registrar Nueva Aplicación", 
            font=("Segoe UI", 13, "bold"),
            fg_color="#00e5ff", 
            hover_color="#00a8ff",
            text_color="#0a0f1d",
            command=self.open_add_app_popup
        )
        self.btn_add_app.pack(side="left", padx=5, pady=5)
        
        # Load list initially
        self.refresh_apps_list()
        
        return frame
        
    def refresh_apps_list(self):
        """Re-draws the list of apps inside self.apps_scroll with reordering controls and type badges."""
        for widget in self.apps_scroll.winfo_children():
            widget.destroy()
            
        apps = self.config.get("apps", [])
        
        if not apps:
            lbl_empty = ctk.CTkLabel(
                self.apps_scroll, 
                text="No hay aplicaciones registradas en este momento.", 
                font=("Segoe UI", 12, "italic"),
                text_color="#57606f"
            )
            lbl_empty.pack(pady=40)
            return
            
        for i, app in enumerate(apps):
            app_name = app.get("name", "Desconocido")
            app_path = app.get("path", "")
            app_type = app.get("type", "Programa externo")
            
            row_frame = ctk.CTkFrame(self.apps_scroll, fg_color="#0d1423", border_width=1, border_color="#1b2538", height=66)
            row_frame.pack(fill="x", pady=4)
            row_frame.pack_propagate(False)
            
            # --- LEFT: Reorder Controls (▲ / ☰ / ▼) ---
            reorder_f = ctk.CTkFrame(row_frame, fg_color="transparent", width=38)
            reorder_f.pack(side="left", fill="y", padx=(8, 4), pady=4)
            reorder_f.pack_propagate(False)
            
            # Up Button
            btn_up = ctk.CTkButton(
                reorder_f,
                text="▲",
                font=("Segoe UI", 8, "bold"),
                width=24,
                height=18,
                fg_color="#1c2541" if i > 0 else "#101625",
                hover_color="#00e5ff" if i > 0 else "#101625",
                text_color="#ffffff" if i > 0 else "#334155",
                state="normal" if i > 0 else "disabled",
                command=lambda idx=i: self.move_app(idx, -1)
            )
            btn_up.pack(side="top", pady=1)
            
            # Drag Handle ☰
            lbl_handle = ctk.CTkLabel(
                reorder_f,
                text="☰",
                font=("Segoe UI", 11, "bold"),
                text_color="#747d8c",
                cursor="fleur"
            )
            lbl_handle.pack(side="top", pady=1)
            lbl_handle.bind("<Button-1>", lambda e, idx=i: self.start_app_drag(e, idx))
            lbl_handle.bind("<ButtonRelease-1>", self.stop_app_drag)
            
            # Down Button
            btn_down = ctk.CTkButton(
                reorder_f,
                text="▼",
                font=("Segoe UI", 8, "bold"),
                width=24,
                height=18,
                fg_color="#1c2541" if i < len(apps) - 1 else "#101625",
                hover_color="#00e5ff" if i < len(apps) - 1 else "#101625",
                text_color="#ffffff" if i < len(apps) - 1 else "#334155",
                state="normal" if i < len(apps) - 1 else "disabled",
                command=lambda idx=i: self.move_app(idx, 1)
            )
            btn_down.pack(side="top", pady=1)
            
            # --- CENTER: App Info & Type Badge ---
            info_frame = ctk.CTkFrame(row_frame, fg_color="transparent")
            info_frame.pack(side="left", fill="both", expand=True, padx=8, pady=8)
            
            name_badge_f = ctk.CTkFrame(info_frame, fg_color="transparent")
            name_badge_f.pack(anchor="w", fill="x")
            
            lbl_name = ctk.CTkLabel(
                name_badge_f, 
                text=app_name, 
                font=("Segoe UI", 13, "bold"), 
                text_color="#ffffff"
            )
            lbl_name.pack(side="left")
            
            # Badge styles by type
            if app_type == "API":
                badge_bg = "#082032"
                badge_border = "#00a8ff"
                badge_color = "#00e5ff"
                badge_text = "⚡ API"
            elif app_type == "App nativo":
                badge_bg = "#2d111e"
                badge_border = "#ff4757"
                badge_color = "#ff6b81"
                badge_text = "🛡️ App nativo"
            elif app_type == "Script":
                badge_bg = "#231834"
                badge_border = "#9c88ff"
                badge_color = "#b8a9fc"
                badge_text = "📜 Script"
            else: # Programa externo
                badge_bg = "#11261d"
                badge_border = "#2ed573"
                badge_color = "#2ed573"
                badge_text = "💻 Programa externo"
                
            badge_f = ctk.CTkFrame(
                name_badge_f,
                fg_color=badge_bg,
                border_width=1,
                border_color=badge_border,
                corner_radius=10,
                height=20
            )
            badge_f.pack(side="left", padx=(10, 0))
            
            lbl_badge = ctk.CTkLabel(
                badge_f,
                text=badge_text,
                font=("Segoe UI", 9, "bold"),
                text_color=badge_color
            )
            lbl_badge.pack(padx=8, pady=1)
            
            lbl_path = ctk.CTkLabel(
                info_frame, 
                text=app_path or "[Ruta no especificada]", 
                font=("Consolas", 10), 
                text_color="#718093",
                anchor="w"
            )
            lbl_path.pack(anchor="w", pady=(2, 0))
            
            # --- RIGHT: Actions (Config & Open) ---
            btn_text = "Ejecutar" if app_type == "Script" else "Abrir"
            btn_fg = "#9c88ff" if app_type == "Script" else "#38ef7d"
            btn_hover = "#7d5fff" if app_type == "Script" else "#11998e"
            btn_txt_col = "#ffffff" if app_type == "Script" else "#0a0f1d"

            btn_open = ctk.CTkButton(
                row_frame, 
                text=btn_text, 
                font=("Segoe UI", 11, "bold"),
                fg_color=btn_fg, 
                hover_color=btn_hover,
                text_color=btn_txt_col,
                width=80,
                height=32,
                command=lambda name=app_name: self.open_app_by_name(name)
            )
            btn_open.pack(side="right", padx=15, pady=16)
            
            btn_cfg = ctk.CTkButton(
                row_frame, 
                text="⚙️", 
                font=("Segoe UI", 12, "bold"),
                fg_color="#1c2541", 
                hover_color="#3a0ca3",
                text_color="#ffffff",
                width=36,
                height=32,
                command=lambda idx=i: self.open_app_config_popup(idx)
            )
            btn_cfg.pack(side="right", padx=5, pady=16)

    def move_app(self, index, direction):
        """Moves app at index up (direction=-1) or down (direction=1)."""
        apps = self.config.get("apps", [])
        target_idx = index + direction
        if 0 <= target_idx < len(apps):
            apps[index], apps[target_idx] = apps[target_idx], apps[index]
            self.config["apps"] = apps
            save_config(self.config)
            self.refresh_apps_list()
            self.console_log(f"Aplicación '{apps[target_idx].get('name')}' movida a la posición {target_idx + 1}")

    def start_app_drag(self, event, idx):
        self._drag_app_idx = idx
        self._drag_y_origin = event.y_root

    def stop_app_drag(self, event):
        if hasattr(self, '_drag_app_idx') and self._drag_app_idx is not None:
            delta = event.y_root - self._drag_y_origin
            shift = int(round(delta / 68.0))
            if shift != 0:
                apps = self.config.get("apps", [])
                old_idx = self._drag_app_idx
                new_idx = max(0, min(len(apps) - 1, old_idx + shift))
                if old_idx != new_idx:
                    item = apps.pop(old_idx)
                    apps.insert(new_idx, item)
                    self.config["apps"] = apps
                    save_config(self.config)
                    self.refresh_apps_list()
                    self.console_log(f"Aplicación '{item.get('name')}' reordenada a posición {new_idx + 1}")
            self._drag_app_idx = None

    def remove_app_by_name(self, app_name):
        protected = (
            "image-to-model",
            "image to model (trippo 3d)",
            "image-to-model-cad",
            "image to model (cad)",
            "domotica",
            "satelites",
        )
        if app_name.lower().strip() in protected:
            messagebox.showerror("Error", f"La aplicación del sistema '{app_name}' no puede ser eliminada.")
            return
        if not messagebox.askyesno("Eliminar Aplicación", f"¿Desea eliminar la aplicación '{app_name}' de la consola?"):
            return
        apps = self.config.get("apps", [])
        new_apps = [app for app in apps if app.get("name") != app_name]
        self.config["apps"] = new_apps
        save_config(self.config)
        self.refresh_apps_list()
        self.console_log(f"Aplicación eliminada de la consola: {app_name}")

    def open_app_config_popup(self, app_index):
        """Opens the configuration modal window for a specific app."""
        self.console_log(f"Abriendo panel de configuración para la aplicación en el índice {app_index}...")
        self.after(0, lambda: AppConfigWindow(self, app_index))

    def open_add_app_popup(self):
        """Displays dialog to register a new application."""
        self.after(0, lambda: AddAppWindow(self))

    def is_app_allowed(self, app_name):
        """Checks if an application is authorized in the Central de Aplicaciones."""
        if not app_name:
            return False, None
            
        name_clean = app_name.lower().strip()
        # Native apps by id or alias
        if name_clean in ("image-to-model-cad", "image to model (cad)", "image to cad", "cad"):
            return True, {"name": "Image to model (CAD)", "id": "image-to-model-cad", "type": "App nativo"}
        if name_clean in ("image-to-model", "image to model", "image to model (trippo 3d)", "image to model (tripo 3d)"):
            return True, {"name": "Image to model (Trippo 3d)", "id": "image-to-model", "type": "API"}
        if name_clean in ("domotica", "satelites", "satelite", "satélites"):
            return True, {"name": name_clean, "id": name_clean, "type": "App nativo"}
            
        apps = self.config.get("apps", [])
        # 1. Exact match by name or id
        for app in apps:
            aname = app.get("name", "").lower().strip()
            aid = app.get("id", "").lower().strip() if app.get("id") else ""
            if name_clean == aname or (aid and name_clean == aid):
                return True, app
                
        # 2. Match without extension (e.g. "chrome.exe" -> "chrome")
        req_no_ext = os.path.splitext(name_clean)[0]
        for app in apps:
            aname = app.get("name", "").lower().strip()
            aname_no_ext = os.path.splitext(aname)[0]
            if req_no_ext and (req_no_ext == aname_no_ext or req_no_ext in aname or aname in req_no_ext):
                return True, app
                
        return False, None

    def _infer_target_app_from_task(self, task_description):
        """Infers an authorized external application mentioned in task_description when target_app was omitted."""
        if not task_description:
            return ""
        import re
        task_low = task_description.lower()
        if "image to model (cad)" in task_low or "modelo cad" in task_low or "pieza cad" in task_low:
            return "Image to model (CAD)"
        if "image to model (trippo" in task_low or "tripo3d" in task_low:
            return "Image to model (Trippo 3d)"
        for app in self.config.get("apps", []):
            if app.get("type", "Programa externo") != "Programa externo":
                continue
            aname = str(app.get("name", "")).strip()
            if not aname:
                continue
            pattern = r"\b" + re.escape(aname.lower()) + r"\b"
            if re.search(pattern, task_low):
                return aname
        return ""

    def _get_candidate_exe_names(self, target_app, fallback_name=""):
        """Returns candidate Windows executable basenames and title keywords for an authorized app."""
        exe_Aliases = {
            "chrome": ["chrome.exe"],
            "google chrome": ["chrome.exe"],
            "blender": ["blender.exe"],
            "edge": ["msedge.exe"],
            "microsoft edge": ["msedge.exe"],
            "brave": ["brave.exe"],
            "firefox": ["firefox.exe"],
            "opera": ["opera.exe"],
            "code": ["code.exe"],
            "vscode": ["code.exe"],
            "visual studio code": ["code.exe"],
            "postman": ["postman.exe"],
            "spotify": ["spotify.exe"],
            "discord": ["discord.exe"],
            "vlc": ["vlc.exe"],
            "word": ["winword.exe"],
            "excel": ["excel.exe"],
            "powerpoint": ["powerpnt.exe"],
            "obs": ["obs64.exe", "obs32.exe"],
            "steam": ["steam.exe"],
        }
        candidate_exes = set()
        title_keywords = []

        app_name = str(target_app.get("name", fallback_name) or fallback_name).strip()
        app_low = app_name.lower()
        path = str(target_app.get("path", "") or "").strip()

        if path and not path.startswith("["):
            base = os.path.basename(path).lower()
            if base.endswith(".exe"):
                candidate_exes.add(base)
            elif base.endswith(".lnk"):
                stem = os.path.splitext(base)[0]
                for key, exes in exe_Aliases.items():
                    if key in stem:
                        candidate_exes.update(exes)

        if app_low in exe_Aliases:
            candidate_exes.update(exe_Aliases[app_low])
        else:
            for key, exes in exe_Aliases.items():
                if key in app_low:
                    candidate_exes.update(exes)

        clean_stem = os.path.splitext(app_low)[0].strip()
        if clean_stem and " " not in clean_stem:
            candidate_exes.add(f"{clean_stem}.exe")

        if len(app_low) >= 3:
            title_keywords.append(app_low)

        return candidate_exes, title_keywords

    def _init_win32_signatures(self):
        """Configures 64-bit safe ctypes signatures for Win32 window management APIs."""
        if getattr(self, "_win32_sigs_ready", False) or os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        u32.IsWindowVisible.argtypes = [wintypes.HWND]
        u32.IsWindowVisible.restype = wintypes.BOOL
        u32.IsIconic.argtypes = [wintypes.HWND]
        u32.IsIconic.restype = wintypes.BOOL
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongW.restype = wintypes.LONG
        u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u32.GetWindowRect.restype = wintypes.BOOL
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.BringWindowToTop.argtypes = [wintypes.HWND]
        u32.BringWindowToTop.restype = wintypes.BOOL
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.restype = wintypes.BOOL
        u32.SetFocus.argtypes = [wintypes.HWND]
        u32.SetFocus.restype = wintypes.HWND
        u32.GetForegroundWindow.argtypes = []
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.AllowSetForegroundWindow.argtypes = [ctypes.c_int]
        u32.AllowSetForegroundWindow.restype = wintypes.BOOL
        u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u32.AttachThreadInput.restype = wintypes.BOOL

        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        dwmapi = getattr(ctypes.windll, "dwmapi", None)
        if dwmapi is not None:
            dwmapi.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD
            ]
            dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

        self._win32_sigs_ready = True

    def _bring_hwnd_to_front(self, hwnd):
        """Restores a minimized Win32 window (preserving maximized state if open) and brings it to the foreground."""
        if os.name != "nt" or not hwnd:
            return False
        import ctypes
        self._init_win32_signatures()
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        SW_RESTORE = 9
        SW_SHOW = 5
        try:
            user32.AllowSetForegroundWindow(-1)
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, SW_SHOW)

            fg_hwnd = user32.GetForegroundWindow()
            fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
            target_tid = user32.GetWindowThreadProcessId(hwnd, None)
            cur_tid = kernel32.GetCurrentThreadId()

            attached_fg = False
            attached_target = False
            if fg_tid and fg_tid != cur_tid:
                attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
            if target_tid and target_tid != cur_tid and target_tid != fg_tid:
                attached_target = bool(user32.AttachThreadInput(cur_tid, target_tid, True))

            try:
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
                user32.SetFocus(hwnd)
            finally:
                if attached_target:
                    user32.AttachThreadInput(cur_tid, target_tid, False)
                if attached_fg:
                    user32.AttachThreadInput(cur_tid, fg_tid, False)

            if user32.GetForegroundWindow() != hwnd:
                # Fallback gentle Alt tap to unlock Windows foreground restriction
                VK_MENU = 0x12
                KEYEVENTF_KEYUP = 0x0002
                user32.keybd_event(VK_MENU, 0, 0, 0)
                user32.SetForegroundWindow(hwnd)
                user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)

            return True
        except Exception as ex:
            logger.debug(f"Could not bring hwnd {hwnd} to front: {ex}")
            return False

    def focus_existing_app_window(self, target_app, fallback_name=""):
        """
        Checks if an authorized external application already has an open window on Windows.
        If found (even if minimized), restores and brings that window to the foreground.
        Returns (True, window_title) if found and activated, otherwise (False, '').
        """
        if os.name != "nt":
            return False, ""

        import ctypes, re
        from ctypes import wintypes

        self._init_win32_signatures()
        candidate_exes, title_keywords = self._get_candidate_exe_names(target_app, fallback_name)
        if not candidate_exes and not title_keywords:
            return False, ""

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        dwmapi = getattr(ctypes.windll, "dwmapi", None)
        own_pid = os.getpid()

        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_APPWINDOW = 0x00040000
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        exe_matches = []
        title_matches = []

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _enum_cb(hwnd, lparam):
            try:
                if not hwnd or not user32.IsWindowVisible(hwnd):
                    return True
                tlen = user32.GetWindowTextLengthW(hwnd)
                if tlen <= 0:
                    return True

                ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                if (ex_style & WS_EX_TOOLWINDOW) and not (ex_style & WS_EX_APPWINDOW):
                    return True

                if dwmapi is not None:
                    cloaked = ctypes.c_int(0)
                    if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:
                        if cloaked.value != 0:
                            return True

                is_min = bool(user32.IsIconic(hwnd))
                if not is_min:
                    rect = wintypes.RECT()
                    if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                        if (rect.right - rect.left) < 120 or (rect.bottom - rect.top) < 80:
                            return True

                tbuf = ctypes.create_unicode_buffer(tlen + 1)
                user32.GetWindowTextW(hwnd, tbuf, tlen + 1)
                win_title = tbuf.value.strip()
                if not win_title or win_title in ("Program Manager", "Default IME", "MSCTFIME UI"):
                    return True

                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value == own_pid:
                    return True

                exe_base = ""
                hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
                if hproc:
                    try:
                        pbuf = ctypes.create_unicode_buffer(1024)
                        psize = wintypes.DWORD(1024)
                        if kernel32.QueryFullProcessImageNameW(hproc, 0, pbuf, ctypes.byref(psize)):
                            exe_base = os.path.basename(pbuf.value).lower()
                    finally:
                        kernel32.CloseHandle(hproc)

                if exe_base and exe_base in candidate_exes:
                    exe_matches.append((hwnd, win_title))
                    return True

                low_title = win_title.lower()
                for kw in title_keywords:
                    if re.search(r"\b" + re.escape(kw) + r"\b", low_title):
                        title_matches.append((hwnd, win_title))
                        break
            except Exception:
                pass
            return True

        try:
            user32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
        except Exception as ex:
            logger.debug(f"Window enumeration error: {ex}")
            return False, ""

        chosen = exe_matches[0] if exe_matches else (title_matches[0] if title_matches else None)
        if not chosen:
            return False, ""

        best_hwnd, best_title = chosen
        if self._bring_hwnd_to_front(best_hwnd):
            return True, best_title
        return False, ""

    def _open_or_focus_native_window(self, key, window_cls, label_text):
        """Opens a native Stark window or brings its existing instance to the front if already open."""
        if not hasattr(self, "_open_native_windows"):
            self._open_native_windows = {}

        def _show_on_ui():
            existing = self._open_native_windows.get(key)
            if existing is not None:
                try:
                    if existing.winfo_exists():
                        existing.deiconify()
                        existing.lift()
                        existing.focus_force()
                        return
                except Exception:
                    pass
            self._open_native_windows[key] = window_cls(self)

        self.console_log(f"Abriendo o activando ventana nativa {label_text}...")
        self.after(0, _show_on_ui)
        return f"Éxito: Se ha abierto o traído al frente la aplicación nativa {label_text}."

    def open_app_by_name(self, app_name, notify=True, reuse_existing=True, allow_defer=True):
        """Launches the external application, script, or system program ONLY if authorized in apps.
        If reuse_existing is True and an external program already has an open window, restores & focuses it."""
        name_lower = app_name.lower().strip()
        
        allowed, target_app = self.is_app_allowed(app_name)
        if not allowed or not target_app:
            denial_msg = (
                f"Acceso denegado: Por protocolos de seguridad de Stark Industries, no tengo permitido abrir o ejecutar '{app_name}'. "
                "El programa no se encuentra registrado en la Central de Aplicaciones autorizadas. "
                "Para poder utilizarlo, debe registrarlo primero en la pestaña de Apps."
            )
            self.console_log(f"🛑 [SEGURIDAD]: {denial_msg}")
            return denial_msg

        if allow_defer and self._defer_actions_mode:
            disp_name = target_app.get("name", app_name)
            self._deferred_action_queue.append(
                lambda: self.open_app_by_name(app_name, notify=notify, reuse_existing=reuse_existing, allow_defer=False)
            )
            return f"Éxito: '{disp_name}' autorizado y programado para abrirse/activarse tras tu respuesta en voz."

        if target_app.get("id"):
            app_id = target_app["id"].lower().strip()
            if app_id == "image-to-model-cad":
                return self._open_or_focus_native_window("image-to-model-cad", ImageToCADWindow, "Image to model (CAD)")
            elif app_id == "image-to-model":
                return self._open_or_focus_native_window("image-to-model", ImageToModelWindow, "Image to model (Trippo 3d)")
            elif app_id == "domotica":
                return self._open_or_focus_native_window("domotica", DomoticaWindow, "Domótica")
            elif app_id == "satelites":
                return self._open_or_focus_native_window("satelites", SatellitesWindow, "Radar de Satélites")
                
        # Fallback native matches
        if name_lower in ("image-to-model-cad", "image to model (cad)", "image to cad"):
            return self._open_or_focus_native_window("image-to-model-cad", ImageToCADWindow, "Image to model (CAD)")
        elif name_lower in ("image-to-model", "image to model", "image to model (trippo 3d)", "image to model (tripo 3d)"):
            return self._open_or_focus_native_window("image-to-model", ImageToModelWindow, "Image to model (Trippo 3d)")
        elif name_lower == "domotica":
            return self._open_or_focus_native_window("domotica", DomoticaWindow, "Domótica")
        elif name_lower in ("satelites", "satélite", "satélites"):
            return self._open_or_focus_native_window("satelites", SatellitesWindow, "Radar de Satélites")
            
        path = target_app.get("path", "").strip()
        app_type = target_app.get("type", "Programa externo")
        app_display_name = target_app.get("name", app_name)
        
        import shutil, subprocess
        try:
            # --- SCRIPT EXECUTION ---
            if app_type == "Script" or (path and path.lower().endswith(('.py', '.pyw', '.bat', '.cmd', '.ps1', '.sh'))):
                if not path:
                    error_msg = f"La aplicación '{app_display_name}' está autorizada pero no tiene una ruta configurada."
                    self.console_log(error_msg)
                    return f"Error: {error_msg}"
                
                self.console_log(f"Ejecutando script autorizado: {app_display_name} ({path})...")
                if os.path.exists(path):
                    abs_path = os.path.abspath(path)
                    script_dir = os.path.dirname(abs_path)
                    ext = os.path.splitext(abs_path)[1].lower()
                    
                    if ext in ('.py',):
                        proc = subprocess.Popen(
                            [sys.executable, abs_path], 
                            cwd=script_dir, 
                            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0
                        )
                        if notify:
                            self._watch_script_process(proc, app_display_name)
                        return f"Éxito: Se ha ejecutado el script de Python autorizado '{app_display_name}' ({abs_path})."
                    elif ext in ('.pyw',):
                        pyw = sys.executable.replace("python.exe", "pythonw.exe")
                        py_exec = pyw if os.path.exists(pyw) else sys.executable
                        proc = subprocess.Popen([py_exec, abs_path], cwd=script_dir)
                        if notify:
                            self._watch_script_process(proc, app_display_name)
                        return f"Éxito: Se ha ejecutado el script de Python autorizado '{app_display_name}' ({abs_path})."
                    elif ext in ('.bat', '.cmd'):
                        proc = subprocess.Popen(
                            [abs_path], 
                            cwd=script_dir, 
                            shell=True, 
                            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0
                        )
                        if notify:
                            self._watch_script_process(proc, app_display_name)
                        return f"Éxito: Se ha ejecutado el archivo por lotes autorizado '{app_display_name}' ({abs_path})."
                    elif ext == '.ps1':
                        proc = subprocess.Popen(
                            ["powershell", "-ExecutionPolicy", "Bypass", "-File", abs_path], 
                            cwd=script_dir, 
                            creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0
                        )
                        if notify:
                            self._watch_script_process(proc, app_display_name)
                        return f"Éxito: Se ha ejecutado el script de PowerShell autorizado '{app_display_name}' ({abs_path})."
                    else:
                        if os.name == 'nt':
                            os.startfile(abs_path)
                            if notify:
                                self.notify_task_completion(
                                    "🚀 J.A.R.V.I.S. — Script Iniciado",
                                    f"Se ha ejecutado '{app_display_name}'.",
                                    level="info"
                                )
                        else:
                            proc = subprocess.Popen([abs_path], cwd=script_dir)
                            if notify:
                                self._watch_script_process(proc, app_display_name)
                        return f"Éxito: Se ha ejecutado el script autorizado '{app_display_name}' ({abs_path})."
                else:
                    return f"Error: No se encontró el archivo del script autorizado '{app_display_name}' en la ruta '{path}'."

            # --- EXTERNAL PROGRAM EXECUTION (Check existing open window FIRST!) ---
            if reuse_existing:
                already_open, win_title = self.focus_existing_app_window(target_app, app_name)
                if already_open:
                    self.console_log(
                        f"Nueva aplicación no requerida — '{app_display_name}' ya está abierto ('{win_title}'). Ventana restaurada y traída al frente."
                    )
                    if notify:
                        self.notify_task_completion(
                            "🪟 J.A.R.V.I.S. — Ventana Activada",
                            f"'{app_display_name}' ya estaba abierto; se trajo su ventana al frente.",
                            level="info"
                        )
                    return f"Éxito: '{app_display_name}' ya estaba abierto; se restauró y trajo su ventana existente al frente."

            if path and os.path.exists(path):
                self.console_log(f"Abriendo aplicación externa autorizada: {app_display_name} ({path})...")
                subprocess.Popen([path], creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0)
                if notify:
                    self.notify_task_completion(
                        "🚀 J.A.R.V.I.S. — Aplicación Lista",
                        f"'{app_display_name}' se ha abierto correctamente.",
                        level="info"
                    )
                return f"Éxito: Se ha lanzado '{app_display_name}' desde su ruta física autorizada."
            else:
                # If path is empty or an alias for this explicitly whitelisted app
                resolved_cmd = shutil.which(path) if path else (shutil.which(app_display_name.lower()) or shutil.which(name_lower))
                if resolved_cmd:
                    self.console_log(f"Abriendo aplicación externa autorizada vía alias: {app_display_name} ({resolved_cmd})...")
                    subprocess.Popen([resolved_cmd], creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == 'nt' else 0)
                    if notify:
                        self.notify_task_completion(
                            "🚀 J.A.R.V.I.S. — Aplicación Lista",
                            f"'{app_display_name}' se ha abierto correctamente.",
                            level="info"
                        )
                    return f"Éxito: Se lanzó la aplicación autorizada '{app_display_name}' a través de alias del sistema."
                else:
                    error_msg = f"La aplicación '{app_display_name}' está autorizada en la lista pero no se encontró un ejecutable configurado válido."
                    self.console_log(error_msg)
                    return f"Error: {error_msg}"
        except Exception as e:
            error_msg = f"Excepción al ejecutar la aplicación autorizada '{app_display_name}': {str(e)}"
            self.console_log(error_msg)
            return f"Error: {error_msg}"

    def console_log(self, text):
        """Prints styled operational messages in the terminal inspired by windows_ai_controller."""
        if _JARVIS_CONSOLE is None:
            logger.info(text)
            return

        msg = str(text).strip()
        low = msg.lower()
        if "[seguridad]" in low or "acceso denegado" in low:
            clean_sec = msg.replace("🛑 [SEGURIDAD]:", "").strip()
            _JARVIS_CONSOLE.print(_RichPanel(
                f"[bold red]🛡️ PROTOCOLO DE SEGURIDAD STARK — ACCESO DENEGADO[/bold red]\n\n"
                f"[white]{_rich_escape(clean_sec)}[/white]",
                border_style="red",
                box=_rich_box.ROUNDED,
                padding=(0, 1)
            ))
        elif "🛑" in msg or "error" in low or "excepción" in low:
            _JARVIS_CONSOLE.print(f"[bold red]✖ {_rich_escape(msg)}[/bold red]")
        elif "advertencia" in low or "nota al abrir" in low or "⚠" in msg:
            _JARVIS_CONSOLE.print(f"[bold yellow]⚠ {_rich_escape(msg)}[/bold yellow]")
        elif any(k in low for k in ("ejecutando", "abriendo", "iniciando control", "iniciando o enfocando")):
            _JARVIS_CONSOLE.print(f"[bold magenta]▶ {_rich_escape(msg)}[/bold magenta]")
        elif any(k in low for k in ("nueva aplicación", "editada", "reordenada", "movida")):
            _JARVIS_CONSOLE.print(f"[bold green]✔ {_rich_escape(msg)}[/bold green]")
        else:
            _JARVIS_CONSOLE.print(f"[dim cyan]ℹ {_rich_escape(msg)}[/dim cyan]")

    console_log._is_rich_terminal = True

    # ==========================================
    # MEMORY, SCHEDULES & FONT PERSONALIZATION
    # ==========================================
    def apply_font_size(self, pt_size):
        """Applies user-selected font size live across chat input and all existing/new chat bubbles."""
        try:
            pt = max(10, min(22, int(pt_size)))
        except Exception:
            pt = 13
        self.chat_font_size = pt
        if hasattr(self, "chat_input"):
            self.chat_input.configure(font=("Segoe UI", pt))
        alive = []
        for lbl in self._bubble_text_labels:
            try:
                if lbl.winfo_exists():
                    if hasattr(lbl, "set_font_size"):
                        lbl.set_font_size(pt)
                    else:
                        lbl.configure(font=("Segoe UI", pt))
                    alive.append(lbl)
            except Exception:
                pass
        self._bubble_text_labels = alive

    def _refresh_ai_prompt_in_place(self):
        """Updates the active AI client's system prompt immediately when memory or profile changes."""
        if self.jarvis_ai and hasattr(self.jarvis_ai, "update_system_instruction"):
            try:
                self.jarvis_ai.update_system_instruction(self.build_effective_system_prompt())
            except Exception as ex:
                logger.debug(f"Could not hot-reload system prompt: {ex}")

    def handle_save_memory_tool(self, key, value, category="preferencia"):
        try:
            saved = self.memory_store.upsert(key, value, category)
            self._refresh_ai_prompt_in_place()
            self.console_log(f"Nueva aplicación/memoria guardada: [{saved['key']}] = {saved['value']}")
            if hasattr(self, "memory_list_container"):
                self.after(0, self.refresh_memory_cards_in_config)
            return f"Éxito: Guardado en memoria permanente — '{saved['key']}': '{saved['value']}'."
        except Exception as ex:
            return f"Error al guardar en memoria: {ex}"

    def handle_delete_memory_tool(self, key):
        removed = self.memory_store.delete(key)
        if removed:
            self._refresh_ai_prompt_in_place()
            if hasattr(self, "memory_list_container"):
                self.after(0, self.refresh_memory_cards_in_config)
            return f"Éxito: Se eliminó el recuerdo '{key}' de la memoria permanente."
        return f"No se encontró ningún recuerdo coincidente con '{key}'."

    def handle_create_schedule_tool(self, title, schedule_type="reminder", delay_minutes=0.0, time_hhmm="", repeat="once", ai_action_prompt=""):
        try:
            item = self.schedule_manager.add_schedule(
                title=title,
                schedule_type=schedule_type,
                delay_minutes=delay_minutes,
                time_hhmm=time_hhmm,
                repeat=repeat,
                ai_action_prompt=ai_action_prompt
            )
            self.console_log(f"Nueva aplicación/programación creada: '{item['title']}' ({item['type']} • {item['time_hhmm']} • {item['repeat']})")
            self.after(0, self.refresh_schedules_list)
            rem_desc = ScheduleManager.format_remaining(item)
            extra = f" | Acción automática: '{ai_action_prompt}'" if ai_action_prompt else ""
            return f"Éxito: Programación '{item['title']}' registrada correctamente ({rem_desc}){extra}."
        except Exception as ex:
            return f"Error al crear programación: {ex}"

    def handle_manage_schedules_tool(self, action="list", target=""):
        act = str(action or "list").strip().lower()
        if act in ("delete", "cancel", "remove", "eliminar", "cancelar"):
            ok = self.schedule_manager.delete_schedule(target)
            self.after(0, self.refresh_schedules_list)
            if ok:
                return f"Éxito: Se canceló/eliminó la programación '{target}'."
            return f"No se encontró ninguna programación activa que coincida con '{target}'."

        items = self.schedule_manager.list_all()
        if not items:
            return "Actualmente no hay temporizadores, alarmas ni recordatorios registrados."
        lines = [
            f"- [{it['id']}] ({it['type']}) '{it['title']}' -> {ScheduleManager.format_remaining(it)}"
            + (f" | Acción IA: {it['ai_action_prompt']}" if it.get("ai_action_prompt") else "")
            for it in items
        ]
        return "Programaciones registradas:\n" + "\n".join(lines)

    def _on_schedule_triggered(self, item):
        """Invoked from ScheduleManager daemon thread when a timer, alarm, reminder, or AI routine fires."""
        title = item.get("title", "Aviso programado")
        stype = item.get("type", "reminder")
        ai_cmd = str(item.get("ai_action_prompt", "") or "").strip()

        # Subtle system chime on Windows
        if os.name == "nt" and self.config.get("desktop_notifications", True):
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except Exception:
                pass

        self.after(0, self.refresh_schedules_list)

        if ai_cmd:
            # Autonomous AI Routine (e.g. "Every morning at 8:00 AM play my favorite song on YouTube")
            banner_title = "🤖 J.A.R.V.I.S. — Rutina Automática"
            msg_chat = f"⏰ Ejecutando rutina programada: **{title}**\nOrden: *{ai_cmd}*"
            self.notify_task_completion(banner_title, f"{title}: {ai_cmd}", level="info")
            self.after(0, lambda: self.add_chat_bubble("J.A.R.V.I.S.", msg_chat))

            def _run_routine():
                prep = self._prepare_pipelined_tts(f"Iniciando rutina programada: {title}.", force_speak=True)
                self._play_pipelined_tts(prep, force_speak=True)
                if self.jarvis_ai:
                    self.process_ai_response(ai_cmd)

            threading.Thread(target=_run_routine, daemon=True).start()
        else:
            type_titles = {
                "timer": "⏳ J.A.R.V.I.S. — Temporizador Finalizado",
                "alarm": "⏰ J.A.R.V.I.S. — Alarma",
                "reminder": "🔔 J.A.R.V.I.S. — Recordatorio",
            }
            hdr = type_titles.get(stype, "🔔 J.A.R.V.I.S. — Aviso")
            user_title = self.config.get("user_title", "Señor")
            spoken_msg = f"{user_title}, tiene un aviso programado: {title}."
            self.notify_task_completion(hdr, title, level="success")
            self.after(0, lambda: self.add_chat_bubble("J.A.R.V.I.S.", f"{hdr}\n{title}"))

            def _speak_alert():
                prep = self._prepare_pipelined_tts(spoken_msg, force_speak=True)
                self._play_pipelined_tts(prep, force_speak=True)

            threading.Thread(target=_speak_alert, daemon=True).start()

    # ==========================================
    # VIEW: SCHEDULES (Temporizadores, Alarmas, Recordatorios & Rutinas)
    # ==========================================
    def create_schedules_view(self):
        frame = ctk.CTkFrame(self.views_container, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=0)
        frame.grid_rowconfigure(1, weight=0)
        frame.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        header.grid_columnconfigure(0, weight=1)

        title_col = ctk.CTkFrame(header, fg_color="transparent")
        title_col.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_col,
            text="PROGRAMACIONES, ALARMAS Y RUTINAS IA",
            font=("Segoe UI", 18, "bold"),
            text_color="#00e5ff"
        ).pack(anchor="w")
        ctk.CTkLabel(
            title_col,
            text="Temporizadores en vivo, recordatorios y tareas que J.A.R.V.I.S. ejecuta automáticamente a la hora indicada.",
            font=("Segoe UI", 11),
            text_color="#57606f"
        ).pack(anchor="w")

        ctk.CTkButton(
            header,
            text="+ Nueva Programación",
            font=("Segoe UI", 12, "bold"),
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            height=36,
            command=lambda: AddScheduleWindow(self)
        ).grid(row=0, column=1, sticky="e", padx=(10, 0))

        # Tip banner showing natural voice/chat examples
        tip_box = ctk.CTkFrame(frame, fg_color="#091428", border_width=1, border_color="#1b2538", corner_radius=8)
        tip_box.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        ctk.CTkLabel(
            tip_box,
            text='💡 También puedes pedirlo en el Chat o por Voz: "Jarvis, avísame en 15 minutos que revise la entrega" o "Todas las mañanas a las 8 am reproduce en YouTube mi canción favorita".',
            font=("Segoe UI", 11),
            text_color="#a5b1c2",
            wraplength=760,
            justify="left"
        ).pack(anchor="w", padx=12, pady=7)

        self.schedules_scroll = ctk.CTkScrollableFrame(frame, fg_color="#080c16", border_width=1, border_color="#1b2538")
        self.schedules_scroll.grid(row=2, column=0, sticky="nsew", pady=4)
        self.schedules_scroll.grid_columnconfigure(0, weight=1)

        self.refresh_schedules_list()
        return frame

    def refresh_schedules_list(self):
        if not hasattr(self, "schedules_scroll"):
            return
        for w in self.schedules_scroll.winfo_children():
            w.destroy()
        self._schedule_countdown_labels = []

        items = self.schedule_manager.list_all()
        if not items:
            ctk.CTkLabel(
                self.schedules_scroll,
                text="No hay programaciones registradas aún.\nPulsa '+ Nueva Programación' o pídele un recordatorio / rutina a J.A.R.V.I.S. en el chat.",
                font=("Segoe UI", 13),
                text_color="#57606f",
                justify="center"
            ).pack(pady=45)
            return

        badge_meta = {
            "timer": ("⏳ TEMPORIZADOR", "#00e5ff"),
            "reminder": ("🔔 RECORDATORIO", "#ffb300"),
            "alarm": ("⏰ ALARMA", "#ff6b81"),
            "routine": ("🤖 RUTINA IA", "#a55eea"),
        }

        # Show active items first, completed/paused below
        items_sorted = sorted(items, key=lambda x: (0 if x.get("enabled", True) else 1))
        for item in items_sorted:
            sid = item["id"]
            stype = item.get("type", "reminder")
            badge_txt, badge_col = badge_meta.get(stype, ("🔔 AVISO", "#00e5ff"))
            is_enabled = bool(item.get("enabled", True))

            card = ctk.CTkFrame(
                self.schedules_scroll,
                fg_color="#0e1726" if is_enabled else "#0a0f1a",
                border_width=1,
                border_color=badge_col if is_enabled else "#1b2538",
                corner_radius=8
            )
            card.pack(fill="x", padx=12, pady=6)
            card.grid_columnconfigure(0, weight=1)

            left = ctk.CTkFrame(card, fg_color="transparent")
            left.grid(row=0, column=0, sticky="ew", padx=14, pady=10)

            top_row = ctk.CTkFrame(left, fg_color="transparent")
            top_row.pack(fill="x")
            ctk.CTkLabel(top_row, text=badge_txt, font=("Segoe UI", 10, "bold"), text_color=badge_col).pack(side="left", padx=(0, 10))

            lbl_rem = ctk.CTkLabel(
                top_row,
                text=ScheduleManager.format_remaining(item),
                font=("Consolas", 11, "bold"),
                text_color="#2ed573" if is_enabled else "#57606f"
            )
            lbl_rem.pack(side="left")
            self._schedule_countdown_labels.append((sid, lbl_rem))

            ctk.CTkLabel(
                left,
                text=item.get("title", ""),
                font=("Segoe UI", 14, "bold"),
                text_color="#ffffff" if is_enabled else "#7f8fa6",
                anchor="w"
            ).pack(anchor="w", pady=(3, 1))

            if item.get("ai_action_prompt"):
                ctk.CTkLabel(
                    left,
                    text=f"⚡ Orden automática: {item['ai_action_prompt']}",
                    font=("Segoe UI", 11, "italic"),
                    text_color="#a5b1c2",
                    anchor="w",
                    wraplength=560,
                    justify="left"
                ).pack(anchor="w", pady=(1, 0))

            right = ctk.CTkFrame(card, fg_color="transparent")
            right.grid(row=0, column=1, sticky="e", padx=12, pady=10)

            sw = ctk.CTkSwitch(
                right,
                text="Activa" if is_enabled else "Pausa",
                font=("Segoe UI", 11),
                progress_color="#00e5ff",
                command=lambda i=sid: self._on_toggle_schedule_ui(i)
            )
            if is_enabled:
                sw.select()
            else:
                sw.deselect()
            sw.pack(side="left", padx=(0, 10))

            ctk.CTkButton(
                right,
                text="🗑",
                width=34,
                height=30,
                fg_color="#e84118",
                hover_color="#c23616",
                command=lambda i=sid: self._on_delete_schedule_ui(i)
            ).pack(side="left")

    def _on_toggle_schedule_ui(self, schedule_id):
        self.schedule_manager.toggle_schedule(schedule_id)
        self.refresh_schedules_list()

    def _on_delete_schedule_ui(self, schedule_id):
        self.schedule_manager.delete_schedule(schedule_id)
        self.refresh_schedules_list()

    def _tick_schedules_ui(self):
        """Updates live countdown labels every second when schedules exist."""
        try:
            if self._schedule_countdown_labels and self.active_frame == getattr(self, "view_schedules", None):
                by_id = {s["id"]: s for s in self.schedule_manager.list_all()}
                for sid, lbl in list(self._schedule_countdown_labels):
                    if sid in by_id and lbl.winfo_exists():
                        lbl.configure(text=ScheduleManager.format_remaining(by_id[sid]))
        except Exception:
            pass
        self.after(1000, self._tick_schedules_ui)

    # ==========================================
    # VIEW: CONFIGURATION & PERSONALIZATION
    # ==========================================
    def create_config_view(self):
        frame = ctk.CTkFrame(self.views_container, fg_color="transparent")
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=0)
        frame.grid_rowconfigure(1, weight=1)

        header = ctk.CTkFrame(frame, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ctk.CTkLabel(header, text="CENTRAL DE CONFIGURACIÓN Y PERSONALIZACIÓN", font=("Segoe UI", 18, "bold"), text_color="#00e5ff").pack(anchor="w")
        ctk.CTkLabel(
            header,
            text="Personaliza cómo se comporta J.A.R.V.I.S., tu perfil y memoria permanente, apariencia, voz y credenciales.",
            font=("Segoe UI", 11),
            text_color="#57606f"
        ).pack(anchor="w")

        scroll_body = ctk.CTkScrollableFrame(frame, fg_color="#080c16", border_width=1, border_color="#1b2538")
        scroll_body.grid(row=1, column=0, sticky="nsew", pady=4)
        scroll_body.grid_columnconfigure(0, weight=1)

        # -------------------------------------------------------
        # 1. COMPORTAMIENTO Y PERSONALIDAD DE J.A.R.V.I.S.
        # -------------------------------------------------------
        ctk.CTkLabel(
            scroll_body,
            text="🤖 COMPORTAMIENTO Y PERSONALIDAD DE J.A.R.V.I.S.",
            font=("Segoe UI", 13, "bold"),
            text_color="#00e5ff"
        ).pack(anchor="w", padx=15, pady=(15, 8))

        frame_persona = ctk.CTkFrame(scroll_body, fg_color="#0e1726", border_width=1, border_color="#1f2d40", corner_radius=8)
        frame_persona.pack(fill="x", padx=20, pady=(0, 15))

        row_p1 = ctk.CTkFrame(frame_persona, fg_color="transparent")
        row_p1.pack(fill="x", padx=15, pady=(12, 6))

        ctk.CTkLabel(row_p1, text="Cómo debe llamarte:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.opt_user_title = ctk.CTkOptionMenu(
            row_p1,
            values=["Señor", "Jefe", "Creador", "Mi nombre", "Amigo"],
            width=150
        )
        self.opt_user_title.pack(side="left", padx=(0, 20))

        ctk.CTkLabel(row_p1, text="Estilo de personalidad:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.opt_personality = ctk.CTkOptionMenu(
            row_p1,
            values=[
                "Clásico Stark (Sofisticado y leal)",
                "Directo y Conciso",
                "Sarcástico e Ingenioso",
                "Amigable y Cercano",
                "Técnico y Académico"
            ],
            width=250
        )
        self.opt_personality.pack(side="left")

        row_p2 = ctk.CTkFrame(frame_persona, fg_color="transparent")
        row_p2.pack(fill="x", padx=15, pady=(4, 8))
        ctk.CTkLabel(row_p2, text="Extensión de las respuestas:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.opt_resp_length = ctk.CTkOptionMenu(
            row_p2,
            values=["Breve y al grano", "Equilibrada", "Detallada"],
            width=180
        )
        self.opt_resp_length.pack(side="left")

        ctk.CTkLabel(
            frame_persona,
            text="Instrucciones base del sistema (Cómo actúa J.A.R.V.I.S.):",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2"
        ).pack(anchor="w", padx=15, pady=(4, 2))
        self.txt_system_prompt = ctk.CTkTextbox(frame_persona, height=90, fg_color="#080c16", border_width=1, border_color="#1b2538", font=("Segoe UI", 11))
        self.txt_system_prompt.pack(fill="x", padx=15, pady=(0, 14))

        # -------------------------------------------------------
        # 2. COSAS SOBRE MÍ Y MEMORIA PERMANENTE DEL USUARIO
        # -------------------------------------------------------
        ctk.CTkLabel(
            scroll_body,
            text="👤 COSAS SOBRE MÍ Y MEMORIA PERMANENTE",
            font=("Segoe UI", 13, "bold"),
            text_color="#ffb300"
        ).pack(anchor="w", padx=15, pady=(5, 8))

        frame_about = ctk.CTkFrame(scroll_body, fg_color="#0e1726", border_width=1, border_color="#1f2d40", corner_radius=8)
        frame_about.pack(fill="x", padx=20, pady=(0, 15))

        row_name = ctk.CTkFrame(frame_about, fg_color="transparent")
        row_name.pack(fill="x", padx=15, pady=(12, 6))
        ctk.CTkLabel(row_name, text="Tu Nombre:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 10))
        self.ent_user_name = ctk.CTkEntry(row_name, width=240, placeholder_text="Ej: Edwin / Mau")
        self.ent_user_name.pack(side="left")

        ctk.CTkLabel(
            frame_about,
            text="Cosas sobre mí (canción favorita, gustos, qué estudias/trabajas, rutinas, preferencias):",
            font=("Segoe UI", 11, "bold"),
            text_color="#a5b1c2"
        ).pack(anchor="w", padx=15, pady=(4, 2))
        self.txt_about_me = ctk.CTkTextbox(frame_about, height=85, fg_color="#080c16", border_width=1, border_color="#1b2538", font=("Segoe UI", 12))
        self.txt_about_me.pack(fill="x", padx=15, pady=(0, 10))

        # Learned Memories Manager inside Config
        ctk.CTkLabel(
            frame_about,
            text="🧠 Recuerdos guardados en la Memoria Permanente de J.A.R.V.I.S.:",
            font=("Segoe UI", 11, "bold"),
            text_color="#00e5ff"
        ).pack(anchor="w", padx=15, pady=(4, 4))

        add_mem_row = ctk.CTkFrame(frame_about, fg_color="transparent")
        add_mem_row.pack(fill="x", padx=15, pady=(0, 6))
        self.ent_mem_key = ctk.CTkEntry(add_mem_row, width=170, placeholder_text="Dato (ej. Canción favorita)")
        self.ent_mem_key.pack(side="left", padx=(0, 6))
        self.ent_mem_val = ctk.CTkEntry(add_mem_row, placeholder_text="Valor (ej. Viva La Vida - Coldplay)")
        self.ent_mem_val.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(
            add_mem_row,
            text="+ Guardar Recuerdo",
            width=135,
            fg_color="#10ac84",
            hover_color="#1dd1a1",
            font=("Segoe UI", 11, "bold"),
            command=self._add_memory_from_config_ui
        ).pack(side="right")

        self.memory_list_container = ctk.CTkFrame(frame_about, fg_color="#080c16", corner_radius=6)
        self.memory_list_container.pack(fill="x", padx=15, pady=(2, 14))

        # -------------------------------------------------------
        # 3. APARIENCIA, FUENTE, VOZ Y SISTEMA
        # -------------------------------------------------------
        ctk.CTkLabel(
            scroll_body,
            text="🎨 APARIENCIA, TAMAÑO DE FUENTE, VOZ Y AVISOS",
            font=("Segoe UI", 13, "bold"),
            text_color="#00e5ff"
        ).pack(anchor="w", padx=15, pady=(5, 8))

        frame_ui = ctk.CTkFrame(scroll_body, fg_color="#0e1726", border_width=1, border_color="#1f2d40", corner_radius=8)
        frame_ui.pack(fill="x", padx=20, pady=(0, 15))

        row_ui1 = ctk.CTkFrame(frame_ui, fg_color="transparent")
        row_ui1.pack(fill="x", padx=15, pady=(12, 8))

        ctk.CTkLabel(row_ui1, text="Tamaño de fuente del chat:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.opt_font_size = ctk.CTkOptionMenu(
            row_ui1,
            values=["Pequeña (11)", "Normal (13)", "Grande (15)", "Extra Grande (17)"],
            width=165,
            command=self._on_font_option_preview
        )
        self.opt_font_size.pack(side="left", padx=(0, 22))

        ctk.CTkLabel(row_ui1, text="Velocidad de voz (TTS):", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2").pack(side="left", padx=(0, 8))
        self.opt_tts_speed = ctk.CTkOptionMenu(
            row_ui1,
            values=["Pausada (-10%)", "Normal (+0%)", "Rápida (+15%)", "Muy rápida (+25%)"],
            width=165
        )
        self.opt_tts_speed.pack(side="left")

        row_ui2 = ctk.CTkFrame(frame_ui, fg_color="transparent")
        row_ui2.pack(fill="x", padx=15, pady=(4, 14))

        self.sw_wake_word = ctk.CTkSwitch(
            row_ui2,
            text='Requerir palabra clave "Jarvis" en Live Talking',
            font=("Segoe UI", 11),
            progress_color="#00e5ff"
        )
        self.sw_wake_word.pack(side="left", padx=(0, 24))

        self.sw_notifications = ctk.CTkSwitch(
            row_ui2,
            text="Notificaciones nativas de escritorio y sonido al terminar tareas/alarmas",
            font=("Segoe UI", 11),
            progress_color="#2ed573"
        )
        self.sw_notifications.pack(side="left")

        # -------------------------------------------------------
        # 4. CREDENCIALES DE IA (DEEPSEEK / GEMINI)
        # -------------------------------------------------------
        ctk.CTkLabel(
            scroll_body,
            text="🔑 PROVEEDOR Y CREDENCIALES DE INTELIGENCIA ARTIFICIAL",
            font=("Segoe UI", 13, "bold"),
            text_color="#00e5ff"
        ).pack(anchor="w", padx=15, pady=(5, 8))

        self.lbl_provider_sel = ctk.CTkLabel(scroll_body, text="Proveedor de IA Activo:", font=("Segoe UI", 11, "bold"), text_color="#a5b1c2")
        self.lbl_provider_sel.pack(anchor="w", padx=20, pady=2)

        self.opt_ai_provider = ctk.CTkOptionMenu(
            scroll_body,
            values=["DeepSeek", "Gemini"],
            width=250,
            command=self.on_ai_provider_changed
        )
        self.opt_ai_provider.pack(anchor="w", padx=20, pady=(0, 12))

        self.frame_deepseek = ctk.CTkFrame(scroll_body, fg_color="#0e1726", border_width=1, border_color="#1f2d40", corner_radius=6)
        self.frame_deepseek.pack(fill="x", padx=20, pady=(0, 12))
        ctk.CTkLabel(self.frame_deepseek, text="Configuración DeepSeek", font=("Segoe UI", 12, "bold"), text_color="#00d2d3").pack(anchor="w", padx=15, pady=(10, 5))
        ctk.CTkLabel(self.frame_deepseek, text="DeepSeek API Key:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(anchor="w", padx=15, pady=2)
        self.ent_deepseek_key = ctk.CTkEntry(self.frame_deepseek, placeholder_text="sk-...", width=480, show="*")
        self.ent_deepseek_key.pack(anchor="w", padx=15, pady=(0, 8))
        ctk.CTkLabel(self.frame_deepseek, text="Modelo de DeepSeek:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(anchor="w", padx=15, pady=2)
        self.opt_deepseek_model = ctk.CTkOptionMenu(
            self.frame_deepseek,
            values=["deepseek-v4-pro", "deepseek-flash", "deepseek-chat", "deepseek-reasoner"],
            width=250
        )
        self.opt_deepseek_model.pack(anchor="w", padx=15, pady=(0, 12))

        self.frame_gemini = ctk.CTkFrame(scroll_body, fg_color="#0e1726", border_width=1, border_color="#1f2d40", corner_radius=6)
        self.frame_gemini.pack(fill="x", padx=20, pady=(0, 15))
        ctk.CTkLabel(self.frame_gemini, text="Configuración Gemini AI", font=("Segoe UI", 12, "bold"), text_color="#00e5ff").pack(anchor="w", padx=15, pady=(10, 5))
        ctk.CTkLabel(self.frame_gemini, text="Gemini API Key:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(anchor="w", padx=15, pady=2)
        self.ent_api_key = ctk.CTkEntry(self.frame_gemini, placeholder_text="AIzaSy...", width=480, show="*")
        self.ent_api_key.pack(anchor="w", padx=15, pady=(0, 8))
        ctk.CTkLabel(self.frame_gemini, text="Modelo de Gemini:", font=("Segoe UI", 11), text_color="#a5b1c2").pack(anchor="w", padx=15, pady=2)
        self.opt_model = ctk.CTkOptionMenu(
            self.frame_gemini,
            values=[
                "gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-3.6-flash",
                "gemini-3.1-pro", "gemini-3.1-flash-lite", "gemini-3-flash",
                "gemini-1.5-flash", "gemini-1.5-pro"
            ],
            width=250
        )
        self.opt_model.pack(anchor="w", padx=15, pady=(0, 12))

        # Save Configuration Button
        self.btn_save_config = ctk.CTkButton(
            scroll_body,
            text="💾 GUARDAR PERSONALIZACIÓN Y CONECTAR SISTEMA",
            font=("Segoe UI", 13, "bold"),
            fg_color="#00a8ff",
            hover_color="#00c0ff",
            height=42,
            command=self.save_config_from_fields
        )
        self.btn_save_config.pack(anchor="w", padx=20, pady=(6, 30))

        return frame

    def _on_font_option_preview(self, selection):
        import re
        m = re.search(r"(\d+)", str(selection))
        if m:
            self.apply_font_size(int(m.group(1)))

    def _add_memory_from_config_ui(self):
        k = self.ent_mem_key.get().strip()
        v = self.ent_mem_val.get().strip()
        if not k or not v:
            self.show_toast("Ingrese dato y valor para recordar")
            return
        self.memory_store.upsert(k, v, "preferencia")
        self.ent_mem_key.delete(0, "end")
        self.ent_mem_val.delete(0, "end")
        self.refresh_memory_cards_in_config()
        self._refresh_ai_prompt_in_place()
        self.show_toast("Recuerdo guardado en memoria")

    def _delete_memory_from_config_ui(self, mem_id):
        self.memory_store.delete(mem_id)
        self.refresh_memory_cards_in_config()
        self._refresh_ai_prompt_in_place()

    def refresh_memory_cards_in_config(self):
        if not hasattr(self, "memory_list_container"):
            return
        for w in self.memory_list_container.winfo_children():
            w.destroy()

        items = self.memory_store.list_all()
        if not items:
            ctk.CTkLabel(
                self.memory_list_container,
                text="Sin recuerdos guardados todavía. Puedes añadir uno arriba o decirle cosas a J.A.R.V.I.S. en el chat.",
                font=("Segoe UI", 11),
                text_color="#57606f"
            ).pack(anchor="w", padx=10, pady=8)
            return

        for it in items:
            row = ctk.CTkFrame(self.memory_list_container, fg_color="#0e1726", corner_radius=6)
            row.pack(fill="x", padx=8, pady=3)
            ctk.CTkLabel(
                row,
                text=f"• {it.get('key')}: ",
                font=("Segoe UI", 11, "bold"),
                text_color="#00e5ff"
            ).pack(side="left", padx=(10, 2), pady=5)
            ctk.CTkLabel(
                row,
                text=str(it.get("value", "")),
                font=("Segoe UI", 11),
                text_color="#ecf0f1"
            ).pack(side="left", pady=5)
            ctk.CTkButton(
                row,
                text="✕",
                width=24,
                height=22,
                fg_color="#e84118",
                hover_color="#c23616",
                font=("Segoe UI", 10, "bold"),
                command=lambda mid=it["id"]: self._delete_memory_from_config_ui(mid)
            ).pack(side="right", padx=6, pady=4)

    def on_ai_provider_changed(self, provider):
        """Highlights the active provider section."""
        if provider == "DeepSeek":
            self.frame_deepseek.configure(border_color="#00d2d3", border_width=2)
            self.frame_gemini.configure(border_color="#1f2d40", border_width=1)
        else:
            self.frame_gemini.configure(border_color="#00e5ff", border_width=2)
            self.frame_deepseek.configure(border_color="#1f2d40", border_width=1)

    def load_config_values_into_fields(self):
        """Fills all personalization, memory, appearance, and API widgets with current config values."""
        provider = self.config.get("ai_provider", "DeepSeek")
        if provider in self.opt_ai_provider._values:
            self.opt_ai_provider.set(provider)
        self.on_ai_provider_changed(provider)

        # Behavior & Persona
        utitle = self.config.get("user_title", "Señor")
        if utitle in self.opt_user_title._values:
            self.opt_user_title.set(utitle)

        pstyle = self.config.get("personality_style", "Clásico Stark (Sofisticado y leal)")
        if pstyle in self.opt_personality._values:
            self.opt_personality.set(pstyle)

        rlen = self.config.get("response_length", "Equilibrada")
        if rlen in self.opt_resp_length._values:
            self.opt_resp_length.set(rlen)

        self.txt_system_prompt.delete("1.0", "end")
        self.txt_system_prompt.insert("1.0", self.config.get("system_prompt", ""))

        # About Me & Memories
        self.ent_user_name.delete(0, "end")
        self.ent_user_name.insert(0, self.config.get("user_name", ""))

        self.txt_about_me.delete("1.0", "end")
        self.txt_about_me.insert("1.0", self.config.get("about_me", ""))
        self.refresh_memory_cards_in_config()

        # Font, Voice & Switches
        fsize = int(self.config.get("font_size", 13) or 13)
        font_map = {11: "Pequeña (11)", 13: "Normal (13)", 15: "Grande (15)", 17: "Extra Grande (17)"}
        self.opt_font_size.set(font_map.get(fsize, "Normal (13)"))

        rate_val = self.config.get("tts_speed", "+0%")
        rate_map = {
            "-10%": "Pausada (-10%)",
            "+0%": "Normal (+0%)",
            "+15%": "Rápida (+15%)",
            "+25%": "Muy rápida (+25%)",
        }
        self.opt_tts_speed.set(rate_map.get(rate_val, "Normal (+0%)"))

        if self.config.get("wake_word_required", True):
            self.sw_wake_word.select()
        else:
            self.sw_wake_word.deselect()

        if self.config.get("desktop_notifications", True):
            self.sw_notifications.select()
        else:
            self.sw_notifications.deselect()

        # DeepSeek & Gemini Keys
        self.ent_deepseek_key.delete(0, "end")
        self.ent_deepseek_key.insert(0, self.config.get("deepseek_api_key", ""))
        ds_model = self.config.get("deepseek_model", "deepseek-v4-pro")
        if ds_model in self.opt_deepseek_model._values:
            self.opt_deepseek_model.set(ds_model)

        self.ent_api_key.delete(0, "end")
        self.ent_api_key.insert(0, self.config.get("gemini_api_key", ""))
        gem_model = self.config.get("gemini_model", "gemini-3.5-flash")
        if gem_model in self.opt_model._values:
            self.opt_model.set(gem_model)

    def save_config_from_fields(self):
        """Saves all personalization, profile, appearance, and API settings and hot-reloads J.A.R.V.I.S."""
        import re
        self.config["ai_provider"] = self.opt_ai_provider.get()
        self.config["deepseek_api_key"] = self.ent_deepseek_key.get().strip()
        self.config["deepseek_model"] = self.opt_deepseek_model.get()
        self.config["gemini_api_key"] = self.ent_api_key.get().strip()
        self.config["gemini_model"] = self.opt_model.get()

        self.config["user_title"] = self.opt_user_title.get()
        self.config["personality_style"] = self.opt_personality.get()
        self.config["response_length"] = self.opt_resp_length.get()
        sys_txt = self.txt_system_prompt.get("1.0", "end").strip()
        if sys_txt:
            self.config["system_prompt"] = sys_txt

        self.config["user_name"] = self.ent_user_name.get().strip()
        self.config["about_me"] = self.txt_about_me.get("1.0", "end").strip()

        m_font = re.search(r"(\d+)", self.opt_font_size.get())
        fsize = int(m_font.group(1)) if m_font else 13
        self.config["font_size"] = fsize
        self.apply_font_size(fsize)

        rate_sel = self.opt_tts_speed.get()
        m_rate = re.search(r"([+-]\d+%)", rate_sel)
        self.config["tts_speed"] = m_rate.group(1) if m_rate else "+0%"

        self.config["wake_word_required"] = bool(self.sw_wake_word.get())
        self.config["desktop_notifications"] = bool(self.sw_notifications.get())

        if save_config(self.config):
            self.show_toast("Personalización y configuración guardadas")
            messagebox.showinfo("Configuración Guardada", "Toda tu personalización, perfil y configuración han sido guardados con éxito.")
            self.init_ai_client()
            self.update_system_status()
        else:
            messagebox.showerror("Error de Guardado", "No se pudo guardar la configuración en el archivo local.")

if __name__ == "__main__":
    app = JarvisApp()
    app.mainloop()
