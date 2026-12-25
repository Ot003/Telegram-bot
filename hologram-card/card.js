// Everything personal lives here. Change these values, not index.html.
// This file is public once the page is online: only put in what a stranger may see.
window.CARD = {
  sample: true, // set to false once these are your real details

  name: "Alex Rivers",
  title: "Video producer",
  company: "Rivers Studio",
  phone: "+1 555 010 0199",
  email: "alex@example.com",
  website: "https://example.com",

  // Leave one out (or empty) and its icon disappears.
  social: {
    instagram: "https://www.instagram.com/",
    tiktok: "https://www.tiktok.com/",
    youtube: "https://www.youtube.com/",
    linkedin: "https://www.linkedin.com/",
  },

  // What the hologram says. Also shown as captions.
  greeting:
    "Hi, I'm Alex. Thanks for tapping my card. I make short videos for small businesses. Save my contact, and let's talk.",

  // Optional files, placed in this folder:
  audio: "", // "greeting.mp3": your recording. Empty = the phone's built-in voice.
  timing: [], // optional: the second each greeting word starts in the recording
  photo: "", // "me.png": waist-up, plain dark or transparent background.
  video: "", // "me.mp4": a short silent loop. Used instead of the photo.
};
