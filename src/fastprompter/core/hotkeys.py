import ctypes
import ctypes.wintypes

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

# Cache the user32.VkKeyScanW function pointer for layout-aware VK resolution.
# VkKeyScanW converts a character to its virtual-key code and shift state
# based on the current keyboard layout, so hotkeys work on any layout (AZERTY, QWERTZ, etc.).
_VkKeyScanW = ctypes.windll.user32.VkKeyScanW
_VkKeyScanW.argtypes = [ctypes.wintypes.WCHAR]
_VkKeyScanW.restype = ctypes.wintypes.SHORT

# Static VK map for keys that are layout-independent.
# Letter keys (A-Z), digits (0-9), function keys, and named keys like SPACE/ENTER
# have the same VK codes on every Windows keyboard layout.
_STATIC_VK = {
    'A': 0x41, 'B': 0x42, 'C': 0x43, 'D': 0x44, 'E': 0x45, 'F': 0x46, 'G': 0x47, 'H': 0x48,
    'I': 0x49, 'J': 0x4A, 'K': 0x4B, 'L': 0x4C, 'M': 0x4D, 'N': 0x4E, 'O': 0x4F, 'P': 0x50,
    'Q': 0x51, 'R': 0x52, 'S': 0x53, 'T': 0x54, 'U': 0x55, 'V': 0x56, 'W': 0x57, 'X': 0x58,
    'Y': 0x59, 'Z': 0x5A, '0': 0x30, '1': 0x31, '2': 0x32, '3': 0x33, '4': 0x34, '5': 0x35,
    '6': 0x36, '7': 0x37, '8': 0x38, '9': 0x39,
    'F1': 0x70, 'F2': 0x71, 'F3': 0x72, 'F4': 0x73, 'F5': 0x74, 'F6': 0x75,
    'F7': 0x76, 'F8': 0x77, 'F9': 0x78, 'F10': 0x79, 'F11': 0x7A, 'F12': 0x7B,
    'F13': 0x7C, 'F14': 0x7D, 'F15': 0x7E, 'F16': 0x7F,
    'F17': 0x80, 'F18': 0x81, 'F19': 0x82, 'F20': 0x83,
    'F21': 0x84, 'F22': 0x85, 'F23': 0x86, 'F24': 0x87,
    'SPACE': 0x20, 'ENTER': 0x0D, 'ESC': 0x1B, 'TAB': 0x09, 'BACKSPACE': 0x08,
    'INSERT': 0x2D, 'DELETE': 0x2E, 'HOME': 0x24, 'END': 0x23, 'PAGEUP': 0x21, 'PAGEDOWN': 0x22,
    'UP': 0x26, 'DOWN': 0x28, 'LEFT': 0x25, 'RIGHT': 0x27,
    'PRINTSCREEN': 0x2C, 'SCROLLLOCK': 0x91, 'PAUSE': 0x13, 'CAPSLOCK': 0x14, 'NUMLOCK': 0x90,
    # Qt's own spellings, which the Settings capture widget stores verbatim
    # (QKeySequence.toString): 'Return' for the main Enter key, 'Ins', 'Del',
    # 'PgUp', 'PgDown', 'Print'. Without these aliases the captured binding
    # resolved to VK 0 and was saved but never registered (T-1573).
    'RETURN': 0x0D, 'INS': 0x2D, 'DEL': 0x2E,
    'PGUP': 0x21, 'PGDOWN': 0x22, 'PRINT': 0x2C,
    # Fallback US-layout OEM mapping (used if VkKeyScanW fails)
    '`': 0xC0, '-': 0xBD, '=': 0xBB, '[': 0xDB, ']': 0xDD, '\\': 0xDC,
    ';': 0xBA, "'": 0xDE, ',': 0xBC, '.': 0xBE, '/': 0xBF,
}

# Characters that should always use VkKeyScanW for layout-aware resolution.
# These are symbol/OEM characters whose VK codes differ between layouts.
_LAYOUT_DEPENDENT = set("`-=[]\\;',./!@#$%^&*()_+{}|:\"<>?~")

# A shifted symbol and its unshifted partner are the SAME physical key, and a
# global hotkey is a position rather than a character: "Alt+~" means the key
# left of 1, whatever that layout happens to print on it. Every one of these
# was in _LAYOUT_DEPENDENT and in NO fallback map, so on any layout where
# VkKeyScanW cannot produce the character — the Estonian one cannot produce
# `~`, it is a dead key there — _resolve_vk returned VK 0 and RegisterHotKey
# was handed a key that does not exist. That is the reported "Alt+~ does
# nothing on Estonian", and it applied to the whole shifted symbol row.
_SHIFTED_TO_BASE = {
    '~': '`', '!': '1', '@': '2', '#': '3', '$': '4', '%': '5', '^': '6',
    '&': '7', '*': '8', '(': '9', ')': '0', '_': '-', '+': '=',
    '{': '[', '}': ']', '|': '\\', ':': ';', '"': "'", '<': ',', '>': '.',
    '?': '/',
}


def _resolve_vk(key_name: str) -> int:
    """Resolve a key name to its Windows VK code.

    For layout-dependent symbol characters, uses VkKeyScanW to get the
    correct VK code for the current keyboard layout.
    Falls back to the static US-layout mapping if resolution fails.
    """
    # A shifted symbol is the same physical key as its unshifted partner, so
    # resolve the partner: it is the one with a fallback, and it is what the
    # user's finger presses either way.
    key_name = _SHIFTED_TO_BASE.get(key_name, key_name)
    # A single character that is not statically known MUST go through the
    # layout-aware scanner: national letters (Ö, Õ, Ä, Ü, Cyrillic, ...) are
    # capturable by the Settings widget (QKeySequence.toString gives the
    # character) but live on OEM keys whose VK depends on the active layout.
    # Restricting this path to _LAYOUT_DEPENDENT left every non-ASCII letter
    # at VK 0 -- saved, displayed, never registered.
    if len(key_name) == 1 and (key_name in _LAYOUT_DEPENDENT
                               or (key_name not in _STATIC_VK
                                   and key_name.isprintable())):
        ch = key_name if key_name.isupper() else key_name.upper()
        try:
            result = _VkKeyScanW(ch)
            if result != -1:  # -1 means no key produces this character
                vk = result & 0xFF
                if vk > 0:
                    return vk
        except (OSError, AttributeError):
            pass
    # Fall back to static mapping
    return _STATIC_VK.get(key_name, 0)


def parse_hotkey(hotkey_str: str) -> tuple[int, int]:
    if not hotkey_str: return 0, 0
    text = hotkey_str.strip()
    if not text:
        return 0, 0
    # The plus key is ALSO the chord separator, so the Settings capture widget
    # (QKeySequence(Qt.Key.Key_Plus).toString() == "+") renders it as a
    # trailing "++" ("Ctrl++", "Ctrl+Shift++"), and a bare capture as "+".
    # Splitting on '+' alone left the key name empty and returned VK 0, so the
    # binding was saved, shown, and silently never registered.
    if text == "+":
        key_name, modifier_text = "+", ""
    elif text.endswith("++"):
        key_name, modifier_text = "+", text[:-2]
    else:
        parts = text.split('+')
        key_name = parts[-1].strip().upper()
        modifier_text = "+".join(parts[:-1])
    modifiers = 0
    for p in modifier_text.upper().split('+'):
        p = p.strip()
        if p == "CTRL": modifiers |= MOD_CONTROL
        elif p == "ALT": modifiers |= MOD_ALT
        elif p == "SHIFT": modifiers |= MOD_SHIFT
        elif p == "WIN": modifiers |= MOD_WIN

    if key_name.startswith('NUMPAD') and key_name[6:].isdigit() and 0 <= int(key_name[6:]) <= 9:
        vk = 0x60 + int(key_name[6:])
    elif key_name.startswith('F') and key_name[1:].isdigit():
        f_num = int(key_name[1:])
        if 1 <= f_num <= 24:
            vk = 0x6F + f_num
        else:
            vk = 0
    else:
        vk = _resolve_vk(key_name)

    return modifiers, vk
