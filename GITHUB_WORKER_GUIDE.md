# GitHub Worker (OPTIONAL — default band hai)

Ye tarika tab chalta hai jab Render mein GH_TOKEN aur GH_REPO dono set hon. Set nahi hon to bot normal tarike se chalta hai.

## Kaise kaam karta hai
Bot -> GitHub Actions workflow chalata hai -> workflow yt-dlp se audio nikalta hai aur ek temporary Release mein rakhta hai
-> bot file download karke Release turant hata deta hai. Render par yt-dlp/Node.js chalta hi nahi.

## Setup
1. GitHub par ek **naya, sirf is kaam ka PRIVATE repo** banao (kisi purane repo mein nahi!).
   Workflow us repo ke saare Releases jo 1 ghante se purane hon, hata deta hai.
2. `music-worker.zip` ke andar ki `.github/workflows/fetch.yml` us repo mein daalo (main branch).
3. Repo -> Settings -> Secrets and variables -> Actions -> New repository secret:
   `YT_COOKIES` = cookies.txt ka poora text (dummy Google account ki).
4. Token banao: GitHub -> Settings -> Developer settings -> Personal access tokens -> Fine-grained tokens.
   Sirf usi repo ko chuno. Repository permissions: **Actions: Read and write**, **Contents: Read and write**.
5. Render -> Environment mein add karo:
   GH_TOKEN = (token), GH_REPO = owner/repo-name
   (optional) GH_WAIT_SEC=200, GH_MAX_PARALLEL=2
6. Save -> redeploy. Logs mein "GitHub worker: <id> ready in ..s" dikhna chahiye.

## Dhyan rakho
- Har gaane mein lagbhag 30-90 second extra lagte hain (workflow start hone ka time).
- YouTube GitHub ke servers ko bhi rok sakta hai — cookies zaroori ho sakti hain.
- Private repo par free plan mein mahine ke 2000 Actions minutes milte hain.
- GitHub ke Actions ke rules saaf kehte hain ki Actions ko repo ke project se alag kaam ke liye
  istemal karna manaa ho sakta hai — account par action ka risk aapka hai. Isliye ye sirf option hai.
- Token kisi ko mat dena, aur Git par upload mat karna.


## V17 notes: long audio and worker wait
- Copy `GitHub/worker-workflow/fetch.yml` into the separate worker repository at `.github/workflows/fetch.yml`.
- The worker workflow accepts audio duration up to 172800 seconds (48 hours) and has a 30-minute job timeout.
- In the Render bot service, set `GH_WAIT_SEC=1800` so the bot waits for the longer workflow. The worker workflow and bot must be updated together.
- `MAX_DURATION_SEC` defaults to 172800 for the local Stream API. `YT_CONCURRENT_FRAGMENTS` defaults to 4; reduce it to 2 on low-memory/unstable hosts.
- 48-hour audio may be very large and can exceed Telegram, GitHub Release, disk, memory, or hosting limits. This setting removes the old 1-hour application filter; it cannot override platform limits or YouTube restrictions.
- HTTP 429 is YouTube rate limiting. Retries use exponential backoff, but repeated requests/IP blocks can still fail.


## V17 Ultra-fast download profile
- Worker workflow: use the separate file `Shizuka_Music_Bot_V17_Worker.yml` in the worker repository at `.github/workflows/fetch.yml`.
- Render environment: `GH_WAIT_SEC=1800` and `MAX_DURATION_SEC=172800`.
- Local yt-dlp: `YT_CONCURRENT_FRAGMENTS=4` (try 2 on a small-memory host). GitHub worker uses 8 concurrent fragments.
- Local API download timeout default is 900 seconds.
- These are speed-oriented settings, not a guarantee: YouTube throttling/429, source format, file size, GitHub Release asset transfer, Render bandwidth, and Telegram upload limits can still slow delivery or fail.
