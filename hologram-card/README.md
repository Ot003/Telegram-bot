# Hologram business card

A web page that opens when someone taps your NFC card: a glowing hologram, a spoken greeting, social links, a save-contact button and a camera view. It is separate from the Telegram bot and needs no server or keys.

## Make it yours

1. Edit `card.js`: name, title, phone, email, links and greeting. Set `sample: false`, which also hides "Try your photo". The page is public, so leave out anything you wouldn't give a stranger.
2. Optional: add files to this folder and name them in `card.js`.
   - `photo`: waist-up JPEG or PNG. With a transparent background it becomes a moving figure that turns, breathes and nods; otherwise it stays a flat picture with a slight sway.
   - `video`: a short silent MP4 loop made from that photo. It replaces the photo.
   - `audio`: an MP3 of you reading the greeting. Without it, the phone's built-in voice reads it. The figure's movement and glow follow the recording. Set `greeting` to the same words.

## Preview

```bash
cd hologram-card && python3 -m http.server 8080   # then open http://localhost:8080
```

## Put it online

Upload this folder to any static host that gives you an `https://` address (Cloudflare Pages, Netlify and so on). The camera view only works over `https://` or on localhost.

## Write the NFC card

1. Get a blank NTAG213 or NTAG215 card.
2. In a free app such as NFC Tools, choose Write, add a URL record with your page's address, and hold the card to the phone.
3. Test it on an iPhone and an Android phone before locking the card. Locking is permanent.

## Limits

- The camera view lays the hologram over the picture. You drag and resize it; it does not stay fixed to a spot in the room.
- With a photo, the lips don't move. That needs a video.
- Movement is off for visitors whose phone is set to reduce motion.
- It plays one greeting and doesn't answer questions.
