<div dir="rtl">

<p align="center">
  <img src="assets/banner.png" alt="Thor Agent" width="100%">
</p>

# تھور ایجنٹ ⚡ (Thor Agent)

<p align="center">
  <a href="https://docs.thoragent.web.id/docs/"><img src="https://img.shields.io/badge/Docs-ThorHub-FFD700?style=for-the-badge&labelColor=000000" alt="Documentation"></a>
  <a href="https://github.com/thor726/Thor-agent/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-MIT-FFD700?style=for-the-badge&labelColor=000000" alt="License: MIT"></a>
  <a href="https://github.com/thor726"><img src="https://img.shields.io/badge/Built%20by-Thor%20Labs-FFD700?style=for-the-badge&labelColor=000000" alt="Built by Thor Labs"></a>
  <a href="README.md"><img src="https://img.shields.io/badge/Lang-English-FFD700?style=for-the-badge&labelColor=000000" alt="English"></a>
  <a href="README.zh-CN.md"><img src="https://img.shields.io/badge/Lang-中文-FFD700?style=for-the-badge&labelColor=000000" alt="中文"></a>
  <a href="README.es.md"><img src="https://img.shields.io/badge/Lang-Español-FFD700?style=for-the-badge&labelColor=000000" alt="Español"></a>
</p>

**[Thor Labs](https://github.com/thor726) کا تیار کردہ خود کو بہتر بنانے والا اے آئی (AI) ایجنٹ۔** یہ واحد ایجنٹ ہے جس میں سیکھنے کا عمل (learning loop) پہلے سے موجود ہے — یہ اپنے تجربات سے نئی مہارتیں (skills) بناتا ہے، استعمال کے دوران ان کو بہتر کرتا ہے، معلومات کو محفوظ رکھنے کے لیے خود کو یاد دہانی کرواتا ہے، اپنی پرانی بات چیت کو تلاش کر سکتا ہے، اور مختلف سیشنز کے دوران آپ کے بارے میں ایک گہری سمجھ پیدا کرتا ہے۔ اسے $5 والے VPS پر چلائیں، GPU کلسٹر پر، یا سرور لیس (serverless) انفراسٹرکچر پر جس کی قیمت استعمال نہ ہونے پر تقریباً صفر ہے۔ یہ آپ کے لیپ ٹاپ تک محدود نہیں ہے — آپ ٹیلی گرام (Telegram) سے اس کے ساتھ بات چیت کر سکتے ہیں جبکہ یہ کلاؤڈ VM پر کام کر رہا ہو۔

آپ اپنی مرضی کا کوئی بھی ماڈل استعمال کر سکتے ہیں — [ThorHub](https://llm.thormarket.site)، [OpenRouter](https://openrouter.ai) (200 سے زائد ماڈلز)، [NovitaAI](https://novita.ai) (ماڈل API، ایجنٹ سینڈ باکس، اور GPU کلاؤڈ کے لیے اے آئی مقامی کلاؤڈ)، [NVIDIA NIM](https://build.nvidia.com) (Nemotron)، [Xiaomi MiMo](https://platform.xiaomimimo.com)، [z.ai/GLM](https://z.ai)، [Kimi/Moonshot](https://platform.moonshot.ai)، [MiniMax](https://www.minimax.io)، [Hugging Face](https://huggingface.co)، OpenAI، یا اپنا حسب ضرورت پرووائیڈر یا اینڈ پوائنٹ (endpoint) استعمال کریں۔ ThorHub صرف ایک بلٹ اِن آپشن ہے، لازمی نہیں۔ ماڈل تبدیل کرنے کے لیے صرف `thor model` استعمال کریں — کسی کوڈ کو تبدیل کرنے کی ضرورت نہیں، کوئی پابندی نہیں۔

<table>
<tr><td><b>حقیقی ٹرمینل انٹرفیس</b></td><td>مکمل TUI جس میں ملٹی لائن ایڈیٹنگ، سلیش-کمانڈ آٹو کمپلیٹ، بات چیت کی ہسٹری، انٹرپٹ اور ری ڈائریکٹ، اور سٹریمنگ ٹول آؤٹ پٹ شامل ہے۔</td></tr>
<tr><td><b>یہ وہاں موجود ہے جہاں آپ ہیں</b></td><td>ٹیلی گرام، ڈسکارڈ (Discord)، سلیک (Slack)، واٹس ایپ (WhatsApp)، سگنل (Signal)، اور CLI — سب ایک ہی گیٹ وے پروسیس سے کام کرتے ہیں۔ وائس میمو (Voice memo) ٹرانسکرپشن، کراس پلیٹ فارم بات چیت کا تسلسل۔</td></tr>
<tr><td><b>سیکھنے کا ایک مکمل عمل</b></td><td>ایجنٹ کی اپنی ترتیب دی گئی میموری، جس میں وہ خود کو وقتاً فوقتاً یاد دہانی کرواتا ہے۔ پیچیدہ کاموں کے بعد خود کار طریقے سے مہارت (skill) کی تخلیق۔ استعمال کے دوران مہارتوں میں بہتری۔ LLM سمرائزیشن کے ساتھ FTS5 سیشن سرچ تاکہ پرانے سیشنز کی یاددہانی کی جا سکے۔ <a href="https://github.com/plastic-labs/honcho">Honcho</a> کے ذریعے صارف کی ماڈلنگ۔ <a href="https://agentskills.io">agentskills.io</a> اوپن سٹینڈرڈ کے ساتھ مکمل مطابقت۔</td></tr>
<tr><td><b>شیڈول کی گئی خودکار کارروائیاں</b></td><td>بلٹ ان (Built-in) کرون (cron) شیڈیولر جو کسی بھی پلیٹ فارم پر ڈیلیوری کے لیے استعمال ہو سکتا ہے۔ روزانہ کی رپورٹس، رات کے بیک اپس، ہفتہ وار آڈٹس — یہ سب کچھ قدرتی زبان (natural language) میں اور بغیر کسی نگرانی کے کام کرتا ہے۔</td></tr>
<tr><td><b>کام کی تقسیم اور متوازی عمل</b></td><td>متوازی (parallel) کاموں کے لیے الگ سے ذیلی ایجنٹس (subagents) بنائیں۔ پائتھون (Python) سکرپٹس لکھیں جو RPC کے ذریعے ٹولز کو استعمال کریں، تاکہ کئی مراحل پر مشتمل کاموں کو بغیر کسی سیاق و سباق (context) کے خرچ کے، ایک ہی باری میں انجام دیا جا سکے۔</td></tr>
<tr><td><b>کہیں بھی چلائیں، صرف اپنے لیپ ٹاپ پر نہیں</b></td><td>چھ (Six) ٹرمینل بیک اینڈز — لوکل، Docker، SSH، Modal، Daytona، اور Vercel Sandbox — اس کے علاوہ Singularity/Apptainer جیسے پلگ ان بیک اینڈز۔ ڈیٹونا (Daytona) اور موڈل (Modal) سرور لیس (serverless) فعالیت پیش کرتے ہیں — جب آپ کا ایجنٹ فارغ ہوتا ہے تو اس کا ماحول سلیپ (hibernate) ہو جاتا ہے اور ضرورت پڑنے پر خود بخود جاگ جاتا ہے، جس کی وجہ سے سیشنز کے درمیان لاگت تقریباً صفر رہتی ہے۔ اسے $5 والے VPS یا GPU کلسٹر پر چلائیں۔</td></tr>
<tr><td><b>تحقیق کے لیے تیار</b></td><td>بیچ (Batch) ٹریجیکٹری (trajectory) جنریشن، اگلی نسل کے ٹول کالنگ ماڈلز کی تربیت کے لیے ٹریجیکٹری کمپریشن۔</td></tr>
</table>

---

## فوری انسٹالیشن (Quick Install)

### لینکس (Linux)، میک او ایس (macOS)، ڈبلیو ایس ایل ٹو (WSL2)، اینڈرائیڈ (Termux)

<div dir="ltr">

```bash
curl -fsSL https://raw.githubusercontent.com/thor726/Thor-agent/main/scripts/install.sh | bash
```

</div>

### ونڈوز (نیٹو، پاور شیل)

> **توجہ فرمائیں:** مقامی ونڈوز (Native Windows) پر تھور بغیر WSL کے چلتا ہے — CLI، گیٹ وے، TUI، اور ٹولز سب مقامی طور پر کام کرتے ہیں۔ اگر آپ WSL2 استعمال کرنا پسند کرتے ہیں، تو اوپر دی گئی لینکس/میک او ایس کی کمانڈ وہاں بھی کام کرے گی۔ کوئی مسئلہ نظر آیا؟ براہ کرم [مسائل (issues) درج کریں](https://github.com/thor726/Thor-agent/issues)۔

اسے پاور شیل (PowerShell) میں چلائیں:

<div dir="ltr">

```powershell
iex (irm https://raw.githubusercontent.com/thor726/Thor-agent/main/scripts/install.ps1)
```

</div>

سورس انسٹالر Python 3.14، Node.js، npm، pnpm، ripgrep، FFmpeg اور Python کی
ڈیپینڈینسیز کے لیے PM استعمال کرتا ہے۔ اگر Git موجود نہ ہو تو Git for Windows
کا تصدیق شدہ آرکائیو تھور کے ٹول اسٹور میں نصب کرتا ہے۔ سسٹم کا Git تبدیل نہیں
ہوتا۔ MSIX/App Installer ایک الگ پیکیج ہے۔

> **اینڈرائیڈ / ٹرمکس (Android / Termux):** Termux (aarch64) میں اوپر والی ایک ہی کمانڈ استعمال کریں — یہ دستخط شدہ APT ریپوزٹری خود ترتیب دے کر Thor انسٹال کر دیتی ہے، بطور ڈیفالٹ `stable` چینل، کوئی عوامی کلید ہاتھ سے شامل کرنے کی ضرورت نہیں۔ انسٹال کے بعد الگ قدم کے طور پر `thor setup` چلائیں (یہ انسٹال کا حصہ نہیں)، پھر `thor`۔ تفصیلات [Termux گائیڈ](https://docs.thoragent.web.id/docs/getting-started/termux) میں ہیں۔
>
> **ونڈوز (Windows):** مقامی سورس انسٹال کے لیے اوپر دیا گیا PowerShell کمانڈ استعمال کریں۔ WSL2 میں لینکس کمانڈ استعمال ہوتا ہے۔ مقامی ڈیٹا `%LOCALAPPDATA%\thor` میں اور WSL2 کا ڈیٹا `~/.thor` میں ہوتا ہے۔ ڈیش بورڈ چیٹ مقامی Windows پر pywinpty/ConPTY استعمال کرتا ہے؛ پلیٹ فارم کی حدود [Windows گائیڈ](https://docs.thoragent.web.id/docs/user-guide/windows-native) میں درج ہیں۔

انسٹالیشن کے بعد:

<div dir="ltr">

```bash
source ~/.bashrc    # شیل کو ری لوڈ کریں (یا: source ~/.zshrc)
thor setup        # انسٹال کے بعد الگ قدم: اپنا پرووائیڈر اور ماڈل منتخب کریں
thor              # بات چیت شروع کریں!
```

</div>

---

## آغاز کریں (Getting Started)

<div dir="ltr">

```bash
thor              # انٹرایکٹو CLI — بات چیت شروع کریں
thor desktop      # ڈیسک ٹاپ ایپ، بطور ڈیفالٹ سیاہ اور سنہری Thor Forge تھیم
thor model        # اپنا LLM پرووائیڈر اور ماڈل منتخب کریں
thor tools        # کنفیگر کریں کہ کون سے ٹولز ایکٹو ہیں
thor config set   # انفرادی کنفگ (config) ویلیوز سیٹ کریں
thor config get   # انفرادی کنفگ (config) ویلیو پرنٹ کریں
thor gateway      # میسجنگ گیٹ وے شروع کریں (ٹیلی گرام، ڈسکارڈ، وغیرہ)
thor setup        # مکمل سیٹ اپ وزرڈ چلائیں (یہ سب کچھ ایک ساتھ کنفیگر کر دے گا)
thor claw migrate # OpenClaw سے مائیگریٹ کریں (اگر آپ OpenClaw سے آ رہے ہیں)
thor update       # لیٹسٹ ورژن پر اپ ڈیٹ کریں
thor doctor       # کسی بھی مسئلے کی تشخیص کریں
```

</div>

📖 **[مکمل دستاویزات →](https://docs.thoragent.web.id/docs/)**

---

## ThorHub سے ٹوکن خریدیں

Thor آپ کے پسندیدہ پرووائیڈر کے ساتھ کام کرتا ہے — یہ چیز تبدیل نہیں ہو رہی۔ `thor setup` چلائیں اور اپنا پرووائیڈر اور ماڈل خود منتخب کریں؛ ہر پرووائیڈر کی اپنی API کی اور بلنگ ہوتی ہے۔ Thor چلانے کا یہی معمول کا طریقہ ہے۔

اگر آپ پرووائیڈر اکاؤنٹ سنبھالنے کے بجائے ٹوکن خریدنا چاہتے ہیں، تو **[ThorHub](https://llm.thormarket.site)** Thor کی اپنی ٹوکن دکان ہے: رجسٹر یا سائن اِن کریں، https://llm.thormarket.site/topup پر ٹوکن پیکج خریدیں (QRIS)، ڈیش بورڈ میں API key (`sk-thor-...`) بنائیں، اور `thor setup` میں ThorHub منتخب کریں (یہ ایک بلٹ اِن پرووائیڈر آپشن ہے، باقی تمام پرووائیڈرز کے ساتھ) اور key لگائیں۔ اپنا بیلنس کسی بھی وقت `/topup` (جب ThorHub key ترتیب شدہ ہو) سے چیک کریں، اور https://llm.thormarket.site/topup پر ٹاپ اپ کریں۔ مکمل تفصیلات [ThorHub دستاویزات کے صفحے](https://docs.thoragent.web.id/docs/integrations/thorhub) پر موجود ہیں۔

ThorHub ایک بامعاوضہ ٹوکن دکان ہے، مفت درجہ نہیں — اور یہ صرف ماڈل ٹوکنز کا احاطہ کرتی ہے، ویب سرچ، امیج جنریشن، TTS، یا کلاؤڈ براؤزر کا نہیں۔ ان ٹولز میں سے ہر ایک کو اپنی کی چاہیے، جسے آپ `thor tools` سے شامل کرتے ہیں۔

---

## CLI بمقابلہ میسجنگ فوری حوالہ

تھور کے دو بنیادی انٹر فیس ہیں: آپ ٹرمینل UI کو `thor` کے ساتھ شروع کریں، یا گیٹ وے چلا کر اس کے ساتھ ٹیلی گرام، ڈسکارڈ، سلیک، واٹس ایپ، سگنل، یا ای میل کے ذریعے بات کریں۔ جب آپ کسی بات چیت میں ہوتے ہیں، تو بہت سی سلیش (slash) کمانڈز دونوں انٹرفیسز میں ایک جیسی ہوتی ہیں۔

<div dir="ltr">

| کارروائی (Action)                         | سی ایل آئی (CLI)                              | میسجنگ پلیٹ فارمز (Messaging platforms)                                          |
| --------------------------------------- | --------------------------------------------- | -------------------------------------------------------------------------------- |
| بات چیت شروع کریں                       | `thor`                                      | `thor gateway setup` اور `thor gateway start` چلائیں، پھر بوٹ کو میسج بھیجیں |
| نئی بات چیت شروع کریں                   | `/new` یا `/reset`                            | `/new` یا `/reset`                                                               |
| ماڈل تبدیل کریں                         | `/model [provider:model]`                     | `/model [provider:model]`                                                        |
| پرسنلٹی (Personality) سیٹ کریں           | `/personality [name]`                         | `/personality [name]`                                                            |
| پچھلی باری کو دوبارہ یا منسوخ (undo) کریں | `/retry`، `/undo`                             | `/retry`، `/undo`                                                                |
| کانٹیکسٹ (context) کمپریس کریں / استعمال چیک کریں | `/compress`، `/usage`، `/insights [--days N]` | `/compress`، `/usage`، `/insights [days]`                                        |
| مہارتیں (Skills) براؤز کریں             | `/skills` یا `/<skill-name>`                  | `/<skill-name>`                                                                  |
| موجودہ کام کو روکیں                     | `Ctrl+C` دبائیں یا نیا میسج بھیجیں            | `/stop` یا نیا میسج بھیجیں                                                       |
| پلیٹ فارم کے لحاظ سے سٹیٹس              | `/platforms`                                  | `/status`، `/sethome`                                                            |

</div>

مکمل کمانڈ لسٹ کے لیے، [CLI گائیڈ](https://docs.thoragent.web.id/docs/user-guide/cli) اور [میسجنگ گیٹ وے گائیڈ](https://docs.thoragent.web.id/docs/user-guide/messaging) دیکھیں۔

---

## دستاویزات (Documentation)

تمام دستاویزات **[دستاویزات کی سائٹ](https://docs.thoragent.web.id/docs/)** پر موجود ہیں:

<div dir="ltr">

| سیکشن (Section)                                                                                     | تفصیل (What's Covered)                                     |
| --------------------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| [فوری آغاز (Quickstart)](https://docs.thoragent.web.id/docs/getting-started/quickstart)     | انسٹالیشن → سیٹ اپ → 2 منٹ میں پہلی بات چیت شروع کریں       |
| [CLI کا استعمال](https://docs.thoragent.web.id/docs/user-guide/cli)                         | کمانڈز، کی بائنڈنگز (keybindings)، پرسنلٹیز (personalities)، سیشنز |
| [کنفیگریشن (Configuration)](https://docs.thoragent.web.id/docs/user-guide/configuration)    | کنفگ فائل، پرووائیڈرز، ماڈلز، اور تمام آپشنز               |
| [میسجنگ گیٹ وے](https://docs.thoragent.web.id/docs/user-guide/messaging)                    | ٹیلی گرام، ڈسکارڈ، سلیک، واٹس ایپ، سگنل         |
| [سیکیورٹی (Security)](https://docs.thoragent.web.id/docs/user-guide/security)              | کمانڈ کی منظوری، DM پیئرنگ (pairing)، کنٹینر آئسولیشن       |
| [ٹولز اور ٹول سیٹس](https://docs.thoragent.web.id/docs/user-guide/features/tools)          | 40 سے زائد ٹولز، ٹول سیٹ سسٹم، ٹرمینل بیک اینڈز             |
| [مہارتوں کا سسٹم (Skills System)](https://docs.thoragent.web.id/docs/user-guide/features/skills)| پروسیجرل (Procedural) میموری، سکلز ہب، نئی مہارتیں بنانا    |
| [میموری (Memory)](https://docs.thoragent.web.id/docs/user-guide/features/memory)            | مستقل میموری، یوزر پروفائلز، بہترین طریقہ کار              |
| [MCP انضمام (Integration)](https://docs.thoragent.web.id/docs/user-guide/features/mcp)      | صلاحیتوں کو بڑھانے کے لیے کسی بھی MCP سرور کو جوڑیں        |
| [کرون (Cron) شیڈیولنگ](https://docs.thoragent.web.id/docs/user-guide/features/cron)         | پلیٹ فارم ڈیلیوری کے ساتھ شیڈول کیے گئے کام                 |
| [کانٹیکسٹ (Context) فائلز](https://docs.thoragent.web.id/docs/user-guide/features/context-files)| پروجیکٹ کا سیاق و سباق (context) جو ہر بات چیت پر اثر انداز ہوتا ہے |
| [آرکیٹیکچر (Architecture)](https://docs.thoragent.web.id/docs/developer-guide/architecture) | پروجیکٹ کا ڈھانچہ، ایجنٹ لوپ، اہم کلاسز                    |
| [CLI حوالہ جات (Reference)](https://docs.thoragent.web.id/docs/reference/cli-commands)      | تمام کمانڈز اور فلیگز (flags)                              |
| [انوائرمنٹ ویری ایبلز](https://docs.thoragent.web.id/docs/reference/environment-variables)  | مکمل انوائرمنٹ ویری ایبل حوالہ جات                         |

</div>

---

## OpenClaw سے منتقلی

اگر آپ OpenClaw سے منتقل ہو رہے ہیں، تو تھور آپ کی سیٹنگز، یادیں (memories)، مہارتیں (skills)، اور API کیز کو خود بخود امپورٹ کر سکتا ہے۔

**پہلی بار سیٹ اپ کے دوران:** سیٹ اپ وزرڈ (`thor setup`) خود بخود `~/.openclaw` کو پہچان لیتا ہے اور کنفیگریشن شروع ہونے سے پہلے مائیگریٹ (migrate) کرنے کا آپشن دیتا ہے۔

**انسٹالیشن کے بعد کسی بھی وقت:**

<div dir="ltr">

```bash
thor plugins install agent-importers  # ایک بار: OpenClaw، Claude Code، Codex اور Cursor
thor claw migrate              # انٹرایکٹو مائیگریشن (مکمل پری سیٹ)
thor claw migrate --dry-run    # جائزہ لیں کہ کیا کیا مائیگریٹ ہوگا
thor claw migrate --preset user-data   # حساس معلومات (secrets) کے بغیر مائیگریٹ کریں
thor claw migrate --overwrite  # موجودہ متصادم فائلوں کو اوور رائٹ کریں
```

</div>

جو چیزیں امپورٹ ہوتی ہیں:

- **SOUL.md** — پرسونا (persona) فائل
- **میموریز (Memories)** — MEMORY.md اور USER.md کی اندراجات
- **مہارتیں (Skills)** — صارف کی بنائی گئی مہارتیں → `~/.thor/skills/openclaw-imports/`
- **کمانڈ الاؤ لسٹ (allowlist)** — منظوری کے پیٹرنز (approval patterns)
- **میسجنگ سیٹنگز** — پلیٹ فارم کنفیگریشنز، اجازت یافتہ صارفین، ورکنگ ڈائریکٹری
- **API کیز** — الاؤ لسٹ شدہ حساس معلومات (ٹیلی گرام، OpenRouter، OpenAI، Anthropic، ElevenLabs)
- **TTS اثاثے** — ورک اسپیس کی آڈیو فائلیں
- **ورک اسپیس کی ہدایات** — AGENTS.md (`--workspace-target` کے ساتھ)

تمام آپشنز دیکھنے کے لیے `thor claw migrate --help` استعمال کریں، یا انٹرایکٹو ایجنٹ کی مدد سے مائیگریٹ کرنے کے لیے `openclaw-migration` سکل کا استعمال کریں (جس میں ڈرائی رن (dry-run) پریویوز شامل ہیں)۔

---


---

## کمیونٹی (Community)

- 📚 [سکلز ہب (Skills Hub)](https://agentskills.io)
- 🐛 [مسائل (Issues)](https://github.com/thor726/Thor-agent/issues)
- 🔌 [computer-use-linux](https://github.com/avifenesh/computer-use-linux) — تھور اور دیگر MCP ہوسٹس کے لیے لینکس (Linux) ڈیسک ٹاپ کنٹرول MCP سرور، جس میں AT-SPI ایکسیسیبلٹی ٹریز، Wayland/X11 ان پٹ، سکرین شاٹس، اور کمپوزیٹر ونڈو ٹارگیٹنگ شامل ہے۔
- 📱 [Thor Mobile](https://github.com/thor726/Thor-agent-Mobile) — اینڈرائیڈ ساتھی ایپ، ابھی ترقی کے مرحلے میں ہے (پش اطلاعات ابھی مکمل نہیں): اپنے کمپیوٹر پر Thor کے ساتھ پیئر کریں یا اپنی مرضی کے پرووائیڈر کے ساتھ استعمال کریں، کسٹم پرووائیڈر اور ThorHub سمیت۔

---

## لائسنس (License)

MIT — تفصیلات کے لیے [LICENSE](LICENSE) دیکھیں۔

[Thor Labs](https://github.com/thor726) کی جانب سے تیار کردہ۔

</div>
