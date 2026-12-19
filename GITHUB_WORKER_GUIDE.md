# GitHub Worker (OPTIONAL — default band hai)

Ye tarika tab chalta hai jab Render mein GH_TOKEN aur GH_REPO dono set hon. Set nahi hon to bot normal tarike se chalta hai.

## Kaise kaam karta hai
Bot -> GitHub Actions workflow chalata hai -> workflow yt-dlp se audio nikalta hai aur ek temporary Release mein rakhta hai
-> bot file download karke Release turant hata deta hai. Render par yt-dlp/Node.js chalta hi nahi.

## Setup
1. GitHub par ek **naya, sirf is kaam ka PRIVATE repo** banao (kisi purane repo mein nahi!).
   Workflow us repo ke saare Releases jo 1 ghante se purane hon, hata deta hai.
2. `fetch.yml` ko EXACT path `.github/workflows/fetch.yml` par daalo (root mein nahi, `.github/workflows/` folder ke andar). Naam alag ho to bhi bot 'fetch-audio' workflow khud dhoondh leta hai.
3. Repo -> Settings -> Secrets and variables -> Actions -> New repository secret:
   `YT_COOKIES` = cookies.txt ka poora text (dummy Google account ki).
4. Token banao: GitHub -> Settings -> Developer settings -> Personal access tokens -> Fine-grained tokens.
   Sirf usi repo ko chuno. Repository permissions: **Actions: Read and write**, **Contents: Read and write**.
5. Render -> Environment mein add karo:
   GH_TOKEN = (token), GH_REPO = owner/repo-name
   (optional) GH_WORKFLOW=fetch.yml, GH_REF=main, GH_WAIT_SEC=300, GH_MAX_PARALLEL=4, MAX_QUEUE=100
6. Save -> redeploy. Logs mein "GitHub worker: <id> ready in ..s" dikhna chahiye.

## Dhyan rakho
- Har gaane mein lagbhag 30-90 second extra lagte hain (workflow start hone ka time).
- YouTube GitHub ke servers ko bhi rok sakta hai — cookies zaroori ho sakti hain.
- Private repo par free plan mein mahine ke 2000 Actions minutes milte hain.
- GitHub ke Actions ke rules saaf kehte hain ki Actions ko repo ke project se alag kaam ke liye
  istemal karna manaa ho sakta hai — account par action ka risk aapka hai. Isliye ye sirf option hai.
- Token kisi ko mat dena, aur Git par upload mat karna.
