# VidClipper

## Product

VidClipper is a local app for cutting short clips out of long YouTube,
Twitch and Kick videos without downloading the entire source video. It runs
on your own machine for one person: there are no accounts and no hosting.

User flow:

1. Paste a video URL.
2. Resolve metadata.
3. Preview/scrub the source video when supported.
4. Select start/end timestamps.
5. Create the clip.
6. The worker fetches only the required media segments.
7. FFmpeg processes the clip.
8. The clip is saved to the local media folder.
9. Watch, download, or publish it from the app.

## Core value proposition

Fast clipping without downloading entire multi-hour videos.

## Vertical clips and captions

Beyond the original 16:9 clip, you can render a vertical 9:16 clip for
TikTok/Reels/Shorts:

- Layout templates: split (facecam over gameplay), picture-in-picture,
  blurred-background fill, and full crop.
- Crop regions are positioned manually on a preview frame of the source.
- Optional burned-in auto-captions, transcribed on the worker with
  faster-whisper (CPU, no GPU), styled via presets.

Vertical/caption clips are always a re-encode (they cannot stream-copy), so
they take longer than original-format clips.

## Title overlay

Any clip, original or vertical, can carry a title: up to 3 lines of text
burned in over the whole clip, at the top, center or bottom, in white on a
translucent box so it reads on any footage. The editor previews it on the
clip's first frame. A title on an original-format clip makes it a re-encode
at the source size.

## Publishing

Connect your YouTube, TikTok, X and Instagram accounts once on the Accounts
page; the backend runs each platform's OAuth flow and stores the tokens.
From a finished clip you can publish directly to YouTube Shorts, TikTok, X
and Instagram Reels, right away or at a scheduled time. Publishing runs as
jobs on the same worker and queue as clip extraction (same retries and crash
recovery), and the worker refreshes expired tokens. Scheduled posts are
listed on the Scheduled page and can be canceled until they start; they go
out only while VidClipper is running (a post whose time passed while it was
stopped goes out when it starts again). Each platform needs an OAuth app you register yourself; see
docs/PUBLISHING-SETUP.md.

My Clips lists the clips created in your browser.

## Constraints

- Maximum clip duration: 5 minutes; maximum source length: 6 hours.
- YouTube, Twitch and Kick.
- Kick does not have an embeddable player.
- Single user on one machine.
- PostgreSQL stores application state, and its job rows are the queue.
- Finished clips are files in the local media folder, served by the API.

## Product priorities

1. Reliability
2. Clip generation speed
3. Low bandwidth consumption
4. Excellent UX
5. Simple to run (one `docker compose up` plus the frontend)

## Non-goals

- Multiple users, accounts, or access control.
- Hosting, cloud deployment, or scaling across machines.
- Downloading entire source videos.
