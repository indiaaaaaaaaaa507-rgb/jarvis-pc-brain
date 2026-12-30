# PC-Brain संचालन गाइड v0.2.1 (`RUNBOOK-HI.md`)

## 1. सुरक्षा स्थिति देखना (`status`)
```powershell
$proj = "C:\Users\pc\.gemini\antigravity\scratch\jarvis-pc-brain"
$env:PYTHONPATH = "$proj\src"
& "$proj\.venv\Scripts\python.exe" -m pc_brain.arm_cli status
```

## 2. एकल स्विच नियंत्रण (`skydive_unified`) और वैकल्पिक मैनुअल Arm
अब `pc-brain` सीधे **Skydive ओवरले** के `Ctrl+Alt+X` / HUD pill pause latch का पालन करता है (`pause_source: "skydive_unified"`) — जब Skydive अनपॉज़्ड हो तो बार-बार PowerShell कमांड चलाने की ज़रूरत नहीं।  
Skydive फ़ाइल गायब, ख़राब या paused होने पर `pc-brain` **fail-closed** ब्लॉक रहता है, और स्पष्ट `emergency_stop` ग्लोबल रूप से सभी प्रोसेस पर लागू रहता है।

किसी एक विशिष्ट सेशन को अलग से मैनुअली आर्म/रिज़्यूम करना हो (केवल यूज़र द्वारा):
पहले `gate_status` से `session` और `pid` लें, फिर वही सेशन आर्म करें:
```powershell
$proj = "C:\Users\pc\.gemini\antigravity\scratch\jarvis-pc-brain"
$env:PYTHONPATH = "$proj\src"
& "$proj\.venv\Scripts\python.exe" -m pc_brain.arm_cli resume --session-id "<SESSION_ID>" --pid <PID> --ttl 1800
```
किसी दूसरी प्रोसेस या पुराने सेशन को यह `arm_cli` अनुमति नहीं मिलती।

## 2.1 तेज़ शॉर्टकट-फर्स्ट टूल (`smart_action`)
अब **29 MCP टूल्स** हैं। `smart_action` एक ही कॉल में `focus_target` (शीर्षक या प्रोसेस नाम जैसे `Telegram`), सुरक्षित `preset` (`24` बिल्ट-इन शॉर्टकट्स) / `hotkey` / `url` / `type_text` चला सकता है। `inspect_screen_map` अब `1.5s` बाउंडेड UIA कैश (`cache_hit`) भी रखता है।

## 3. संवेदनशील रीड (Clipboard / Recent) के लिए एकबारगी Consent Token
`include_clipboard=True` अकेले काम नहीं करता। ज़रूरत होने पर यूज़र एक बार टोकन जारी कर सकता है (एक उपयोग के बाद समाप्त):
```powershell
& "$proj\.venv\Scripts\python.exe" -m pc_brain.arm_cli consent --kind clipboard --session-id "<SESSION_ID>" --ttl 120
```

## 4. तुरंत रोकना (One-Way Global Emergency Stop)
- **शॉर्टकट**: `Ctrl+Alt+X` या double-tap `Esc` (Skydive ओवरले वॉचर में)।
- **कमांड से**:
  ```powershell
  & "$proj\.venv\Scripts\python.exe" -m pc_brain.arm_cli pause --reason "manual_stop"
  ```
- **मॉडल से**: `gate_status(action="pause")` (केवल एकतरफ़ा pause; resume मना)।

## 5. क्लाइंट रीलोड व Rollback
- नया **v0.2.1** कोड व `mcp_config.json` / `config.toml` बदलाव प्रभावी करने के लिए Antigravity (और Codex यदि खुला हो) को रीलोड करें।
- ACL-प्रतिबंधित बैकअप:
  - कोड स्नैपशॉट (R01–R15 से पहले): `C:\Users\pc\.jarvis-pc-brain\backups\pc-brain-pre-r15-20261230-121825`
  - प्रारंभिक v0.1 बैकअप: `C:\Users\pc\.jarvis-pc-brain\backups\pc-brain-20261230-110302`
  - कॉन्फ़िग बैकअप: `C:\Users\pc\.jarvis-pc-brain\backups\configs-20261230-113208`
- **नोट (SQLite v3 माइग्रेशन)**: यदि दो प्रोजेक्ट्स में समान `(category, key)` की प्रविष्टियाँ हों तो `rollback_to_v1` डेटा हानि रोकने के लिए अस्वीकार कर दिया जाता है; वापस जाने के लिए हमेशा verified online SQLite backup (`backup_sqlite`) से रिस्टोर करें।
