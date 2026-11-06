"""The few pages the stores ask for, served by the API until the website exists (talqin.app). The contact address
comes from TALQIN_CONTACT."""
import html
import os

CONTACT = os.environ.get("TALQIN_CONTACT", "")
_contact_ar = f"<p>للتواصل: <a href=\"mailto:{html.escape(CONTACT)}\">{html.escape(CONTACT)}</a></p>" if CONTACT else ""
_contact_en = f"<p>Contact: <a href=\"mailto:{html.escape(CONTACT)}\">{html.escape(CONTACT)}</a></p>" if CONTACT else ""

PRIVACY = f"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Talqin - تلقين: سياسة الخصوصية</title>
<style>body{{font-family:system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;line-height:1.7;color:#1f2937}}
h1,h2{{color:#065f46}} section{{margin-bottom:2.5rem}} [lang=en]{{direction:ltr;text-align:left}}</style></head>
<body>
<section>
<h1>سياسة الخصوصية لتطبيق تلقين</h1>
<p>تلقين يتابع تلاوتك للقرآن ويُظهر موضعك في المصحف.</p>
<h2>الصوت</h2>
<p>يُسمع صوتك على هاتفك نفسه في أغلب الأجهزة، ولا يُرسل إلى أي مكان. الأجهزة التي لا تقدر على ذلك ترسل الصوت أثناء
التلاوة إلى خادمنا ليتابع التلاوة فقط، ولا يُحفظ الصوت ولا يُستعمل لغير ذلك.</p>
<h2>ما يُحفظ</h2>
<p>إعداداتك (اللغة، المظهر، آخر موضع قرأت منه) تُحفظ على هاتفك فقط. لا حساب، ولا إعلانات، ولا تتبّع.</p>
<h2>التنزيلات</h2>
<p>يُنزّل التطبيق مرة واحدة نموذج المتابعة الصغير من Hugging Face، ويطلب نص المصحف من خادمنا ليعرف إن تغيّر.
هذه الطلبات لا تحمل أي معلومات عنك.</p>
{_contact_ar}
</section>
<section lang="en">
<h1>Talqin privacy policy</h1>
<p>Talqin follows your Quran recitation and shows where you are in the Mushaf.</p>
<h2>Your voice</h2>
<p>On most phones your voice is heard on the phone itself and is sent nowhere. Phones that cannot do that send the
audio to our server while you recite, only to follow the recitation; it is not stored or used for anything else.</p>
<h2>What is kept</h2>
<p>Your settings (language, theme, the last place you read from) are kept on your phone only. No account, no ads, no
tracking.</p>
<h2>Downloads</h2>
<p>The app downloads the small following model once from Hugging Face, and asks our server whether the Mushaf text
changed. These requests carry no information about you.</p>
{_contact_en}
</section>
</body></html>
"""
