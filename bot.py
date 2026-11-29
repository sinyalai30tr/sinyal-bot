"""Sinyal + Manga Masası Telegram botu: videoları telefona gönderir, onay/red ve komutları işler.

Birden fazla kanalı yönetir. Her kanalın ayar dosyası CHANNEL_FILES listesindedir
(Sinyal: config.yaml, Manga Masası: kanallar/manga-masasi.yaml). Sabah her kanal için bir video gelir.

Bulutta (GitHub Actions) iki şekilde çalışır:
    python bot.py gunluk    ->  günün videosunu üretir ve Telegram'a gönderir
    python bot.py kontrol   ->  Telegram'daki yeni mesajları/buton basışlarını işler

Telegram'dan kullanılabilecek komutlar:
    /start               ->  botu sahiplen (ilk yazan kişi sahip olur, sonra kilitlenir)
    yeni video / /video  ->  hangi kanal için olduğunu sorar, sonra hemen hazırlar
    manga video          ->  doğrudan Manga Masası videosu
    sinyal video         ->  doğrudan Sinyal videosu
    /durum               ->  onay bekleyen videoları listele
    (videoya yanıt yaz)  ->  o videonun açıklama metnini değiştir
    (sesli mesaj yanıtı) ->  videoyu senin sesinle yeniden hazırla
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime
from html import escape
from pathlib import Path

from trendbot.config import ROOT, load_config, resolve_path
from trendbot.publishers import PLATFORMS, load_accounts, platform_status, publish_all
from trendbot.telegram import Telegram, TelegramError

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass

STATE_PATH = ROOT / "data" / "bot_durum.json"
LISTEN_MINUTES = 30      # Onay bekleyen video varken Telegram'ı canlı dinleme süresi (dk)
JOB_BUDGET_MIN = 40      # GitHub işinin toplam süre sınırı 45 dk; güvenli pay bırak
JOB_START_FILE = Path(tempfile.gettempdir()) / "sinyal_is_baslangic"
MAX_RETRY = 3            # Yapay zekâ yoğunsa kaç kez otomatik tekrar denensin
OFFER_OWN_VOICE = False  # True yapılırsa her videonun altında "kendi sesinle oku" mesajı gönderilir
VIDEO_WORDS = ("yeni video", "/video", "video yap", "video üret", "video uret", "manga video", "sinyal video")
CHANNEL_FILES = ["config.yaml", "kanallar/manga-masasi.yaml"]   # Yönetilen kanallar (sırayla)
ALTERNATE_DAYS = True   # Sabah videosu gün aşırı kanal değiştirir. False = her sabah tüm kanallar
HELP = ("Komutlar:\n"
        "• <b>yeni video</b> → hangi kanal için olduğunu sorarım, sonra hazırlarım (~10 dk)\n"
        "• <b>manga video</b> / <b>sinyal video</b> → doğrudan o kanal için video\n"
        "• <b>/durum</b> → onay bekleyen videolar\n"
        "• Bir videoya <b>yanıt</b> olarak yazarsan, o videonun açıklamasını değiştiririm\n"
        "• Bir videoya <b>sesli mesajla</b> yanıt verirsen, videoyu senin sesinle yeniden hazırlarım\n"
        "• Her sabah 08:00'de günün videosu gelir (bir gün Sinyal, ertesi gün Manga Masası)")


# ---------------- Kanallar ----------------
def channels() -> dict[str, dict]:
    """Kanal kodu -> {ad, config, profil, videos}. Sırası CHANNEL_FILES ile aynıdır."""
    out: dict[str, dict] = {}
    for f in CHANNEL_FILES:
        if not (ROOT / f).exists():
            continue
        cfg = load_config(str(ROOT / f))
        k = cfg.get("kanal") or {}
        kod = k.get("kod") or "sinyal"
        out[kod] = {"kod": kod, "ad": k.get("ad") or kod, "config": f,
                    "profil": (k.get("upload_post_profil") or "").strip(),
                    "videos": resolve_path(cfg["genel"].get("cikti_klasoru", "outputs")) / "videolar"}
    return out


def channel_name(kod: str | None) -> str:
    return channels().get(kod or "sinyal", {}).get("ad", kod or "Sinyal")


def requested(state: dict) -> list[str]:
    """Video istenen kanallar (eski sürümdeki True/False değerini de anlar)."""
    v = state.get("yeni_video_istendi")
    if v is True:
        return ["sinyal"]
    return [k for k in v if isinstance(k, str)] if isinstance(v, list) else []


def request_video(state: dict, kods: list[str]) -> None:
    cur = requested(state)
    state["yeni_video_istendi"] = cur + [k for k in kods if k not in cur]


def channel_buttons() -> dict:
    row = [{"text": f"🎬 {c['ad']}", "callback_data": f"vid:{k}"} for k, c in channels().items()]
    return {"inline_keyboard": [row, [{"text": "🎬🎬 İkisi de", "callback_data": "vid:hepsi"}]]}


# ---------------- Durum dosyası ----------------
def load_state() -> dict:
    if STATE_PATH.exists():
        s = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    else:
        s = {}
    s.setdefault("sahip", os.getenv("TELEGRAM_CHAT_ID") or None)
    s.setdefault("offset", 0)
    s.setdefault("bekleyen", {})   # kısa_kod -> video bilgisi
    s.setdefault("gecmis", [])     # son kararlar (en fazla 50)
    s.setdefault("ses_isleri", [])  # kendi sesinle yeniden üretilecek videolar
    s["yeni_video_istendi"] = requested(s)  # Video istenen kanallar listesi
    if not isinstance(s.get("tekrar_deneme"), dict):
        s["tekrar_deneme"] = {}         # Kanal başına: yapay zekâ yoğunken yapılan otomatik deneme sayısı
    return s


def save_state(s: dict) -> None:
    s["gecmis"] = s["gecmis"][-50:]
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")


def set_output(name: str, value: str) -> None:
    """GitHub Actions'ta sonraki adıma bilgi aktarır."""
    out = os.getenv("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


# ---------------- Mesaj biçimleri ----------------
def caption_for(meta: dict) -> str:
    lines = [f"📺 <b>{escape(channel_name(meta.get('kanal')))}</b>",
             f"🎬 <b>{escape(meta.get('baslik', ''))}</b>",
             f"⏱ {meta.get('sure_sn', 0)} sn · 🔊 {escape(meta.get('ses', ''))} ses", "",
             f"📝 <b>Açıklama</b>\n{escape(meta.get('aciklama', ''))[:450]}"]
    checks = meta.get("dogrulanacaklar") or []
    if checks:
        lines += ["", "✅ <b>Yayından önce kontrol et</b>"] + [f"• {escape(str(c))}" for c in checks[:3]]
    srcs = meta.get("kaynaklar") or []
    if srcs:
        lines += ["", "🔗 " + " · ".join(f'<a href="{escape(s.get("url", ""))}">{escape(str(s.get("kaynak", "kaynak")).split(",")[0])}</a>'
                                          for s in srcs[:3])]
    lines += ["", "<i>Açıklamayı değiştirmek için bu videoya yanıt yaz.</i>"]
    return "\n".join(lines)[:1024]


def buttons(code: str) -> dict:
    return {"inline_keyboard": [[{"text": "✅ Onayla ve paylaş", "callback_data": f"ok:{code}"},
                                 {"text": "❌ Reddet", "callback_data": f"no:{code}"}]]}


def script_message(meta: dict) -> str:
    return ("🎙️ <b>Kendi sesinle seslendirmek ister misin?</b>\n"
            "Bu mesaja (ya da videoya) <b>sesli mesajla yanıt ver</b> ve aşağıdaki metni oku. "
            "Videoyu senin sesinle yeniden hazırlayıp onayına getiririm.\n\n"
            f"<i>{escape(meta.get('senaryo', ''))}</i>")[:4096]


def send_for_approval(tg: Telegram, chat, state: dict, meta: dict, video: Path, code: str | None = None) -> str:
    """Videoyu butonlarla gönderir, seslendirme metnini ayrı mesaj olarak ekler, bekleyenlere kaydeder."""
    code = code or uuid.uuid4().hex[:8]
    msg = tg.send_video(chat, video, caption_for(meta), buttons(code))
    meta["file_id"] = msg["video"]["file_id"]
    meta["message_id"] = msg["message_id"]
    if OFFER_OWN_VOICE and meta.get("ses") != "kendi sesin":
        meta["metin_mesaj_id"] = tg.send_message(chat, script_message(meta), reply_to=msg["message_id"])["message_id"]
    state["bekleyen"][code] = meta
    return code


def active_platforms(acc: dict) -> list[str]:
    return [p for p in PLATFORMS if platform_status(p, acc)[0]]


# ---------------- Görevler ----------------
def videos_dir(kod: str | None = None) -> Path:
    ch = channels().get(kod or "sinyal")
    return ch["videos"] if ch else resolve_path(load_config()["genel"].get("cikti_klasoru", "outputs")) / "videolar"


def cmd_gunluk(tg: Telegram, state: dict, skip_generate: bool = False, only_requested: bool = False) -> None:
    """Kanallar için video üretir ve henüz gönderilmemiş, onay bekleyen videoları Telegram'a yollar.
    Sabah/elle çalıştırmada tüm kanallar; Telegram'dan istendiğinde sadece istenen kanallar."""
    chat = state.get("sahip")
    if not chat:
        print("Bot sahibi yok: önce Telegram'da bota /start yaz.")
        return
    process_voice_jobs(tg, state)
    chs = channels()
    from_control = os.getenv("GITHUB_WORKFLOW", "") == "Telegram kontrol"
    req = requested(state)
    if from_control or only_requested:
        targets = [k for k in req if k in chs]
        if not targets:
            return
    elif ALTERNATE_DAYS and os.getenv("GITHUB_EVENT_NAME") == "schedule" and len(chs) > 1:
        # Sabah otomatik çalışmada gün aşırı: bir gün Sinyal, ertesi gün Manga Masası (ücretsiz kota için)
        kods = list(chs)
        targets = [kods[datetime.now().date().toordinal() % len(kods)]]
    else:
        targets = list(chs)  # Elle "Run workflow": tüm kanallar
    state["yeni_video_istendi"] = [k for k in req if k not in targets]
    retries = state["tekrar_deneme"]
    sent_ids = {v["id"] for v in state["bekleyen"].values()} | {g.get("id") for g in state["gecmis"]}

    for kod in targets:
        ch = chs[kod]
        log_tail = ""
        if not skip_generate:
            print(f"\n===== {ch['ad']}: üretim başlıyor =====")
            proc = subprocess.run([sys.executable, "run_daily.py", "--acma", "--config", ch["config"]], cwd=ROOT,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace")
            print(proc.stdout[-6000:])
            print(proc.stderr[-3000:], file=sys.stderr)
            log_tail = (proc.stdout + proc.stderr)[-600:]
            if proc.returncode == 2:  # run_daily: yapay zekâ cevap vermedi (genelde "yoğunluk")
                retries[kod] = retries.get(kod, 0) + 1
                if retries[kod] <= MAX_RETRY:
                    request_video(state, [kod])  # Kontrol iş akışı ~10 dk sonra tekrar dener
                    tg.send_message(chat, f"⏳ <b>{escape(ch['ad'])}</b>: Google'ın ücretsiz yapay zekâsı şu an çok yoğun. "
                                          f"10 dakika sonra kendim tekrar deneyeceğim ({retries[kod]}/{MAX_RETRY}). "
                                          "Senin bir şey yapmana gerek yok.")
                else:
                    retries[kod] = 0
                    tg.send_message(chat, f"⚠️ <b>{escape(ch['ad'])}</b>: Yapay zekâ birkaç denemede de cevap vermedi. "
                                          "Daha sonra <b>yeni video</b> yazarak tekrar isteyebilirsin.")
                continue
            retries[kod] = 0

        new = []
        vdir = ch["videos"]
        for mp in sorted(vdir.glob("*.json")) if vdir.exists() else []:
            meta = json.loads(mp.read_text(encoding="utf-8"))
            if meta.get("durum") == "onay_bekliyor" and meta["id"] not in sent_ids and (vdir / meta["video"]).exists():
                meta.setdefault("kanal", kod)
                new.append(meta)
        if not new:
            tg.send_message(chat, f"⚠️ <b>{escape(ch['ad'])}</b>: bugün yeni video üretilemedi.\n\n<code>"
                            + escape(log_tail[-500:] or "Yeni haber bulunamadı.") + "</code>")
            continue
        for meta in new:
            code = send_for_approval(tg, chat, state, meta, vdir / meta["video"])
            sent_ids.add(meta["id"])
            print(f"Gönderildi: [{ch['ad']}] {meta['baslik']} ({code})")


def process_voice_jobs(tg: Telegram, state: dict) -> None:
    """Sesli mesajla gelen kayıtlarla videoları yeniden üretir ve onaya sunar."""
    jobs, state["ses_isleri"] = state["ses_isleri"], []
    if not jobs:
        return
    from trendbot.video.maker import remake_with_voice
    acc = load_accounts()
    if not cfg.get("video", {}).get("kanal_adi"):
        cfg.setdefault("video", {})["kanal_adi"] = acc.get("kanal_adi", "")
    chat = state["sahip"]
    for job in jobs:
        old = state["bekleyen"].get(job["code"])
        if not old:
            continue
        kod = old.get("kanal", "sinyal")
        ch = channels().get(kod, {})
        cfg = load_config(str(ROOT / ch["config"])) if ch else load_config()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                voice = tg.download(job["file_id"], Path(tmp) / "ses.ogg")
                new = remake_with_voice(old, voice, videos_dir(kod), cfg)
            new["kanal"] = kod
            new["metin_mesaj_id"] = old.get("metin_mesaj_id")
            # Eski videonun butonlarını kaldır, yerine yenisini gönder
            try:
                tg.edit_markup(chat, old["message_id"])
            except TelegramError:
                pass
            state["bekleyen"].pop(job["code"], None)
            send_for_approval(tg, chat, state, new, videos_dir(kod) / new["video"])
            tg.send_message(chat, "☝️ Videonun <b>senin sesinle</b> hali hazır. Beğendiysen onayla. "
                                  "Tekrar okumak istersen yeni videoya yine sesli mesajla yanıt ver.")
        except Exception as e:  # noqa: BLE001
            tg.send_message(chat, f"⚠️ Sesinle video hazırlanamadı: <code>{escape(str(e)[:300])}</code>")


def handle_decision(tg: Telegram, state: dict, cb: dict) -> None:
    action, _, code = cb.get("data", "").partition(":")
    chat = cb["message"]["chat"]["id"]
    meta = state["bekleyen"].pop(code, None)
    if not meta:
        print(f"  -> {code} bekleyenlerde yok (zaten işlenmiş ya da durum kaydedilememiş)")
        tg.answer_callback(cb["id"], "Bu video zaten işlenmiş.")
        tg.send_message(chat, "⚠️ Bu videoyu bulamadım (daha önce işlenmiş olabilir). "
                              "Yeni bir video için <b>yeni video</b> yazabilirsin.")
        return
    tg.edit_markup(chat, cb["message"]["message_id"])  # Butonları kaldır (çift basmayı önler)
    if action == "no":
        tg.answer_callback(cb["id"], "Reddedildi")
        tg.send_message(chat, f"❌ Reddedildi: <b>{escape(meta['baslik'])}</b>", reply_to=meta.get("message_id"))
        state["gecmis"].append({"id": meta["id"], "karar": "red", "zaman": datetime.now().isoformat(timespec="seconds")})
        return

    tg.answer_callback(cb["id"], "Paylaşılıyor...")
    acc = load_accounts()
    ch = channels().get(meta.get("kanal", "sinyal"), {})
    if ch.get("profil"):  # Her kanalın hesapları Upload-Post'ta ayrı bir profilde
        acc["upload_post"]["kullanici"] = ch["profil"]
    kanal_ad = ch.get("ad", "Sinyal")
    platforms = active_platforms(acc)
    if not platforms:
        tg.send_message(chat, "⚠️ Bağlı platform yok. GitHub'daki gizli bilgileri (UPLOAD_POST_API_KEY, UPLOAD_POST_USER) kontrol et.")
        state["bekleyen"][code] = meta  # Kaybolmasın
        return
    print(f"  -> Paylaşılıyor: {meta['baslik']} -> {', '.join(platforms)}")
    tg.send_message(chat, f"📤 Paylaşılıyor ({escape(kanal_ad)}): <b>{escape(meta['baslik'])}</b> "
                          f"({', '.join(platforms)}). Birkaç dakika sürebilir...")
    with tempfile.TemporaryDirectory() as tmp:
        video = tg.download(meta["file_id"], Path(tmp) / "video.mp4")
        meta = dict(meta, kapak="")
        try:  # Kapak: hook sahnesinden kare (kanal sayfasında "Takip et" yerine başlık görünsün)
            from trendbot.video.ffmpeg import ffmpeg_exe, make_cover
            try:
                ffmpeg_exe()
            except RuntimeError:  # Hafif kurulumda ffmpeg yoksa küçük paketi kur
                subprocess.run([sys.executable, "-m", "pip", "install", "-q", "imageio-ffmpeg"], timeout=180)
            cover = make_cover(video)
            if cover:
                meta["kapak"] = cover.name
        except Exception as e:  # noqa: BLE001 - kapak olmadan da paylaşılır
            print(f"  Kapak çıkarılamadı: {e}")
        results = publish_all(video, meta, platforms, acc)
    print(f"  -> Sonuç: {results}")
    lines = [f"📤 <b>{escape(kanal_ad)}</b> · <b>{escape(meta['baslik'])}</b>"]
    for p, r in results.items():
        icon = "✅" if r.get("ok") else "⚠️"
        link = f' — <a href="{escape(r["url"])}">aç</a>' if r.get("url") else ""
        lines.append(f"{icon} {PLATFORMS[p]['ad']}: {escape(r.get('mesaj', ''))}{link}")
    if not any(r.get("ok") for r in results.values()):
        # Hiçbir yere gidemediyse video kaybolmasın: tekrar onaylanabilsin
        state["bekleyen"][code] = meta
        try:
            tg.edit_markup(chat, meta["message_id"], buttons(code))
        except TelegramError:
            pass
        text = " ".join(str(r.get("mesaj", "")) for r in results.values()).lower()
        if ch.get("profil") and ("profile" in text or "profil" in text):
            lines.append(f"\n💡 Upload-Post'ta <b>{escape(ch['profil'])}</b> adlı profil yok ya da {escape(kanal_ad)} "
                         "hesapları o profile bağlı değil gibi görünüyor.")
        lines.append("\n🔁 Sorunu düzelttikten sonra videonun altındaki <b>Onayla</b>'ya tekrar basabilirsin.")
    tg.send_message(chat, "\n".join(lines), reply_to=meta.get("message_id"))
    if not any(r.get("ok") for r in results.values()):
        return
    state["gecmis"].append({"id": meta["id"], "karar": "onay", "sonuc": {p: r.get("ok") for p, r in results.items()},
                            "zaman": datetime.now().isoformat(timespec="seconds")})


def cmd_kontrol(tg: Telegram, state: dict, wait: int = 0) -> bool:
    """Yeni Telegram güncellemelerini işler. Yeni video istendiyse True döndürür."""
    want_video = False
    updates = tg.get_updates(state["offset"], wait=wait)
    if tg.skipped_updates and state.get("sahip"):
        print("  Telegram'da okunamayan mesajlar atlandı")
        tg.send_message(state["sahip"], "⚠️ Telegram'da takılan birkaç mesajını okuyamadım. "
                                        "Bir videoyu onayladıysan lütfen <b>Onayla</b> butonuna tekrar bas.")
    print(f"Telegram'dan {len(updates)} yeni güncelleme | sahip: {state.get('sahip')} | "
          f"onay bekleyen: {len(state['bekleyen'])} ({', '.join(state['bekleyen']) or '-'})")
    for u in updates:
        state["offset"] = u["update_id"] + 1
        msg, cb = u.get("message"), u.get("callback_query")
        sender = (msg or {}).get("chat", {}).get("id") if msg else cb["message"]["chat"]["id"] if cb else None
        text = ((msg or {}).get("text") or "").strip()

        # İlk /start yazan sahip olur; sonra bot sadece ona cevap verir
        if not state.get("sahip") and msg and text.startswith("/start"):
            state["sahip"] = sender
            tg.send_message(sender, "👋 Merhaba! Ben Sinyal ve Manga Masası'nın video asistanıyım. Bot artık sadece sana cevap verecek.\n\n" + HELP)
            continue
        if str(sender) != str(state.get("sahip")):
            continue  # Yabancılardan gelenleri yok say

        if cb and str(cb.get("data", "")).startswith("vid:"):
            kod = cb["data"].split(":", 1)[1]
            chs = channels()
            kods = list(chs) if kod == "hepsi" else [kod] if kod in chs else []
            tg.answer_callback(cb["id"], "Tamam!")
            try:
                tg.edit_markup(sender, cb["message"]["message_id"])
            except TelegramError:
                pass
            if kods:
                request_video(state, kods)
                want_video = True
                names = " ve ".join(chs[k]["ad"] for k in kods)
                tg.send_message(sender, f"🎬 Tamam, <b>{escape(names)}</b> için video hazırlıyorum. "
                                        "Yaklaşık 10 dakika içinde burada olacak.")
            continue
        if cb:
            print(f"  Buton: {cb.get('data')}")
            try:
                handle_decision(tg, state, cb)
            except Exception as e:  # noqa: BLE001
                tg.send_message(sender, f"⚠️ İşlem sırasında hata: <code>{escape(str(e)[:300])}</code>")
            continue

        low = text.lower()
        reply_to = (msg.get("reply_to_message") or {}).get("message_id")
        target = next((c for c, m in state["bekleyen"].items()
                       if reply_to and reply_to in (m.get("message_id"), m.get("metin_mesaj_id"))), None)
        voice = msg.get("voice") or msg.get("audio")
        if voice and not target and len(state["bekleyen"]) == 1:
            target = next(iter(state["bekleyen"]))  # Tek video bekliyorsa yanıt şart değil
        if voice and target:
            state["ses_isleri"].append({"code": target, "file_id": voice["file_id"]})
            want_video = True
            tg.send_message(sender, "🎙️ Sesin alındı! Videoyu senin sesinle hazırlıyorum, birkaç dakika içinde burada.",
                            reply_to=msg.get("message_id"))
        elif voice:
            tg.send_message(sender, "🎙️ Sesin hangi video için? Lütfen ilgili videoya ya da metin mesajına <b>yanıt</b> olarak gönder.")
        elif reply_to and target and text:
            state["bekleyen"][target]["aciklama"] = text
            tg.send_message(sender, "✏️ Açıklama güncellendi. Onaylarsan bu metinle paylaşılacak.", reply_to=reply_to)
        elif any(w in low for w in VIDEO_WORDS):
            chs = channels()
            kods = [k for k in chs if k in low or chs[k]["ad"].lower() in low]
            if not kods and len(chs) == 1:
                kods = list(chs)
            if kods:
                request_video(state, kods)
                want_video = True
                names = " ve ".join(chs[k]["ad"] for k in kods)
                tg.send_message(sender, f"🎬 Tamam, <b>{escape(names)}</b> için video hazırlıyorum. "
                                        "Yaklaşık 10 dakika içinde burada olacak.")
            else:
                tg.send_message(sender, "🎬 Hangi kanal için video hazırlayayım?", reply_markup=channel_buttons())
        elif low.startswith("/durum"):
            if state["bekleyen"]:
                tg.send_message(sender, "⏳ Onay bekleyenler:\n" + "\n".join(
                    f"• [{escape(channel_name(m.get('kanal')))}] {escape(m['baslik'])}" for m in state["bekleyen"].values()))
            else:
                tg.send_message(sender, "Onay bekleyen video yok.")
        elif low.startswith("/start"):
            if state.pop("yeni_bot", False):
                tg.send_message(sender, "👋 Yeni botuna geçtim, artık buradan çalışıyorum! "
                                        "Eski bottaki videolar burada onaylanamıyor, istersen <b>yeni video</b> yaz.\n\n" + HELP)
            else:
                tg.send_message(sender, HELP)
        elif text:
            tg.send_message(sender, "Bunu anlayamadım 🙂\n\n" + HELP)
    # Önceki denemede yapay zekâ yoğunsa bekleyen otomatik tekrar
    return want_video or bool(requested(state))


def listen(tg: Telegram, state: dict, minutes: int = LISTEN_MINUTES) -> bool:
    """Onay bekleyen video varken Telegram'ı canlı dinler: butona basıldığı anda işler.
    Bekleyen kalmazsa, süre dolarsa ya da yeni video istenirse durur. Yeni video istendiyse True."""
    import time
    # Aynı GitHub işi içindeki tüm adımlar toplam süre sınırını paylaşır
    started = float(JOB_START_FILE.read_text()) if JOB_START_FILE.exists() else time.time()
    left = JOB_BUDGET_MIN * 60 - (time.time() - started) - 60
    minutes = min(minutes, max(0, int(left // 60)))
    if minutes <= 0:
        return False
    end = time.time() + minutes * 60
    print(f"Canlı dinleme: en fazla {minutes} dk (onay bekleyen: {len(state['bekleyen'])})")
    while state["bekleyen"] and time.time() < end:
        try:
            if cmd_kontrol(tg, state, wait=min(50, max(5, int(end - time.time())))):
                return True
        except TelegramError as e:
            print(f"  Dinlerken Telegram hatası: {e}")
            time.sleep(10)
        save_state(state)  # Her turdan sonra kaydet: iş yarıda kesilse de kayıp olmasın
    return False


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "kontrol"
    if not JOB_START_FILE.exists():
        import time
        JOB_START_FILE.write_text(str(time.time()))
    token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    tg = Telegram(token)
    state = load_state()
    # Bot değiştiyse (BotFather'dan yeni bot): eski botun mesaj sırası ve videoları geçersizdir
    bot_id = token.split(":")[0]
    if state.get("bot_id") != bot_id:
        if state.get("bot_id") or state.get("offset"):
            print(f"Yeni bot algılandı ({state.get('bot_id')} -> {bot_id}): mesaj sırası sıfırlandı")
            state["offset"] = 0
            state["bekleyen"] = {}  # Eski botun videoları yeni bottan indirilemez
            state["yeni_bot"] = True
        state["bot_id"] = bot_id
    try:
        if mode == "gunluk":
            cmd_gunluk(tg, state, skip_generate="--uretme" in sys.argv)
            # Video gönderildiyse kapanmadan onayını bekle (butona bastığın anda paylaşılır)
            if os.getenv("GITHUB_ACTIONS") and state["bekleyen"] and listen(tg, state):
                cmd_gunluk(tg, state, only_requested=True)  # Beklerken "yeni video" istendiyse hemen hazırla
        elif mode == "kontrol":
            want = cmd_kontrol(tg, state)
            if not want and os.getenv("GITHUB_ACTIONS") and state["bekleyen"]:
                want = listen(tg, state)
            set_output("video", "1" if want else "0")
        else:
            print(__doc__)
            return 1
    except TelegramError as e:
        print(f"Telegram hatası: {e}")
        return 2
    finally:
        save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
