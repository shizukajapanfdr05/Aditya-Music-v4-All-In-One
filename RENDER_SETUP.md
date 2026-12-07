# Render par setup (bot + API ek hi service mein, 100% free, card nahi)

Is version mein Stream API bot ke andar hi chalti hai. Alag server, VPS ya card ki zaroorat nahi.
Render free par 750 ghante/mahina milte hain = ek service poora mahina chal sakti hai. Isliye sab ek service mein hai.

## 1. Git mein files badlo
Is zip ki saari files apni GitHub repo mein upload karo (purani files replace karo).
(.env ya secrets wali file kabhi upload mat karna.)

## 2. Render mein Environment Variables
Render -> apni service -> Environment. Ye sab hone chahiye:
API_ID, API_HASH, BOT_TOKEN, STRING_SESSION, OWNER_ID, ASSISTANT_USERNAME  (pehle se hain)
STREAM_API_KEYS   = nx_... (apni key)
STREAM_API_KEY    = wahi key
Save karo -> Render khud redeploy karega (5-10 minute).

## 3. YouTube block (zaroori ho sakta hai)
Render ke IP par YouTube kabhi-kabhi "Sign in to confirm you're not a bot" deta hai.
Aisa ho to cookies lagao:
 1. Ek NAYA/dummy Google account banao (apna main account nahi).
 2. Browser ki Incognito/Private window mein youtube.com par us account se login karo.
 3. "Get cookies.txt LOCALLY" extension se youtube.com ki cookies export karo, phir window band kar do.
 4. Render -> Environment -> Secret Files -> Add: Filename = cookies.txt, Contents = file ka poora text.
 5. Env variable: YT_COOKIES_FILE=/etc/secrets/cookies.txt  -> Save.
Cookies kuch hafton mein expire hoti hain, tab dobara export karni padti hain.

## 4. Test
- Browser: https://TUMHARA-SERVICE.onrender.com/health  -> {"status":"ok"}
- Browser: https://TUMHARA-SERVICE.onrender.com/stream/audio/dQw4w9WgXcQ?key=TUMHARI_KEY
- Telegram group mein voice chat chalu karke /play ya /vplay.

## 5. Website ko API se jodo
Vercel -> keysite project -> Environment Variables:
PUBLIC_API_BASE = https://TUMHARA-SERVICE.onrender.com   (bina last /)
Redeploy karo. Website par keys ke saath ye URL dikhega.
Website ki keys API par chalane ke liye Render mein UPSTASH_REDIS_REST_URL aur
UPSTASH_REDIS_REST_TOKEN bhi daalo (Vercel ke Upstash page par KV_REST_API_URL / KV_REST_API_TOKEN wali values).

## Free ki hadein
- Free instance: 512 MB RAM, bahut kam CPU. Audio theek chalega; video (480p) kabhi-kabhi atak sakti hai.
- Bot khud ko ping karta hai taaki Render service soye nahi.
- Zyada log ek saath use karenge to slow ho jayega.
