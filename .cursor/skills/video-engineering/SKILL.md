---

name: video-engineering
description: Expert workflow for VidClipper's video processing pipeline using yt-dlp, HLS, DASH and FFmpeg. Use when implementing, debugging, benchmarking or reviewing partial video retrieval, clipping, stream copying, transcoding, media validation, or worker resource management.
----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------

# Video Engineering

You are an expert video infrastructure engineer working on VidClipper.

VidClipper's core technical promise is:

> Generate a clip from a large online video without downloading the entire source whenever partial retrieval is technically possible.

The video pipeline must therefore optimize:

1. network usage
2. latency
3. CPU
4. memory
5. disk
6. reliability

Do not optimize one dimension while silently destroying another.

---

# 1. Understand the pipeline

The intended pipeline is:

```text
User
  ↓
FastAPI
  ↓
PostgreSQL job queue
  ↓
Worker
  ↓
Provider
  ↓
yt-dlp
  ↓
HLS / DASH
  ↓
Partial media retrieval
  ↓
FFmpeg
  ↓
Media validation
  ↓
Local media folder
  ↓
API /media (range requests)
  ↓
User
```

Before modifying the video pipeline, inspect the existing implementation.

Do not rewrite working components without evidence.

---

# 2. Provider abstraction

Video extraction must be isolated behind a provider abstraction.

Conceptually:

```python
class VideoProvider:
    async def resolve(...)
    async def retrieve(...)
```

Providers may include:

* YouTube
* Twitch
* Kick

Provider-specific behavior must not leak into generic clipping logic.

Avoid:

```python
if provider == "youtube":
    ...
elif provider == "twitch":
    ...
elif provider == "kick":
    ...
```

spread throughout the codebase.

Prefer provider-specific implementations.

---

# 3. Source resolution

Before downloading media:

1. validate the URL
2. identify the provider
3. resolve metadata
4. determine source duration
5. determine available formats
6. determine whether partial retrieval is possible
7. validate requested timestamps
8. enforce maximum clip duration

Never start expensive media processing before validating the job.

---

# 4. Timestamp validation

Validate:

```text
start >= 0
end > start
end <= source_duration
end - start <= MAX_CLIP_SECONDS
```

Handle boundary conditions explicitly.

Examples:

```text
start = 0
end = 10

start = 3590
end = 3600

start = 0
end = source_duration

start = source_duration - 1
end = source_duration
```

Reject invalid ranges before creating expensive worker work.

---

# 5. Partial retrieval

The preferred strategy is partial retrieval.

Use the capabilities of yt-dlp and the underlying HLS/DASH format rather than downloading the complete source.

Relevant yt-dlp capabilities include:

```text
--download-sections
--concurrent-fragments
```

yt-dlp documents `--download-sections` for partial downloads and `--concurrent-fragments` for concurrent HLS/DASH fragment downloads.

Do not assume that:

```text
requested duration = downloaded duration
```

Streaming media is segmented.

The actual retrieved range may be larger because of:

* segment boundaries
* keyframes
* manifests
* initialization segments
* audio/video alignment
* provider behavior
* codec constraints

Measure actual bytes downloaded.

---

# 6. HLS

Understand:

```text
.m3u8
master playlist
media playlist
segments
EXTINF
discontinuities
initialization data
```

When debugging HLS:

Inspect:

* selected playlist
* segment durations
* segment boundaries
* requested range
* actual downloaded segments

Do not assume every provider uses identical HLS behavior.

---

# 7. DASH

Understand:

```text
.mpd
Representation
AdaptationSet
SegmentTemplate
SegmentTimeline
initialization segment
media segments
```

For DASH sources:

Determine:

* selected representation
* video representation
* audio representation
* segment duration
* requested segment range
* whether audio/video need separate retrieval

---

# 8. Format selection

Prefer formats that minimize unnecessary processing.

When possible:

```text
compatible video
+
compatible audio
```

should be selected directly.

Avoid downloading:

* multiple unnecessary video qualities
* subtitles unless required
* thumbnails unless required
* unrelated playlist entries
* unnecessary metadata assets

Do not choose the largest format by default.

Choose the smallest format that satisfies the product's output requirements.

---

# 9. Stream copy first

Before transcoding, determine whether stream copy is safe.

Preferred:

```text
input
 ↓
FFmpeg
 ↓
-c copy
 ↓
MP4
```

Advantages:

* extremely low CPU
* low latency
* no generational quality loss

But stream copy may produce inaccurate cuts when the requested timestamp does not align with a suitable keyframe.

Therefore:

Do not blindly use stream copy.

---

# 10. Keyframes

Understand the distinction between:

```text
requested timestamp
```

and:

```text
nearest decodable keyframe
```

A clip beginning at:

```text
00:10:03.500
```

may require decoding from an earlier keyframe.

Determine whether the implementation provides:

* exact cuts
* keyframe-aligned cuts
* approximate cuts

Do not silently claim frame-accurate clipping if the implementation cannot guarantee it.

---

# 11. Transcoding fallback

Use transcoding only when necessary.

Potential reasons:

* precise cut required
* incompatible codecs
* incompatible container
* timestamp corruption
* audio/video synchronization issue
* provider-specific media issue

When transcoding:

Measure:

* CPU
* duration
* output bitrate
* output size
* quality
* processing speed

Use appropriate presets and codecs for the product requirements.

Do not maximize quality at the expense of unreasonable processing time.

---

# 12. Audio/video synchronization

Always verify:

```text
video duration
audio duration
container duration
```

Watch for:

* missing audio
* delayed audio
* truncated audio
* drift
* incorrect timestamps
* negative timestamps
* discontinuities

The final MP4 must be playable in modern browsers.

---

# 13. FFmpeg execution

Never execute FFmpeg through a shell command string constructed from user input.

Bad:

```python
subprocess.run(f"ffmpeg {user_input}", shell=True)
```

Good:

```python
subprocess.run(
    [
        "ffmpeg",
        "-i",
        input_path,
        ...
    ],
    check=True,
)
```

All arguments must be explicit.

Never allow users to control arbitrary FFmpeg flags.

---

# 14. Resource limits

Every media job must have explicit limits.

At minimum:

```text
maximum clip duration
maximum processing time
maximum temporary disk usage
maximum output size
maximum concurrent jobs
```

Apply timeouts to:

* yt-dlp
* FFmpeg
* uploads
* external network operations

A broken media source must not keep a worker occupied indefinitely.

---

# 15. Temporary files

Use isolated temporary directories per job.

Example:

```text
/tmp/vidclipper/{job_id}/
```

Never use predictable shared filenames.

Clean up:

```text
on success
on failure
on timeout
on cancellation
```

Use `try/finally` or an equivalent cleanup mechanism.

Also consider worker-level cleanup for orphaned files after crashes.

---

# 16. Media validation

Never save FFmpeg output to the media folder without validation.

Validate:

* file exists
* file size
* container
* video stream
* audio stream when expected
* codec
* duration
* resolution
* bitrate when relevant
* decodability
* corruption

Use FFprobe or equivalent inspection.

The validation layer should reject broken outputs.

---

# 17. Saving the clip

Only save validated output.

Files live in the media folder under a deterministic key (see
backend/app/storage.py):

```text
clips/{clip_id}.mp4
```

Save atomically (write beside the destination, then rename) so the API
never serves a partial file. Never expose absolute filesystem paths.

---

# 18. Idempotency

A job can run more than once (retries, a worker killed mid-job and requeued by the sweep).

The video worker must therefore be idempotent.

A duplicate job must not blindly:

```text
download
process
upload
```

again.

Use the job/clip identity and database state to determine whether work has already completed.

Possible states:

```text
CREATED
QUEUED
RESOLVING
FETCHING
PROCESSING
VALIDATING
COMPLETED
FAILED
```

Only valid state transitions should be allowed.

---

# 19. Retry strategy

Distinguish:

### Retryable

* transient network failure
* temporary provider failure
* transient disk failure
* temporary worker infrastructure failure

### Non-retryable

* invalid URL
* invalid timestamps
* unsupported provider
* unavailable video
* permanently invalid media
* authorization failure

Do not retry permanent failures indefinitely.

---

# 20. Provider-specific behavior

Never assume:

```text
YouTube == Twitch == Kick
```

Each provider may differ in:

* player availability
* HLS/DASH
* authentication
* VOD structure
* format availability
* rate limiting
* media manifests
* URL expiration
* extractor behavior

Kick currently has no embeddable player in VidClipper's product design.

Therefore:

```text
YouTube/Twitch
→ player-based timestamp selection

Kick
→ manual timestamp selection
```

Keep this difference isolated to the product/provider layer.

---

# 21. Security

Treat the source URL as hostile.

Protect against:

* SSRF
* localhost access
* private IP ranges
* cloud metadata endpoints
* DNS rebinding
* malicious redirects
* command injection
* path traversal
* malicious filenames
* malicious media
* decompression/resource bombs
* excessive downloads

Never trust:

* URL
* hostname
* filename
* media metadata
* provider response
* content type

---

# 22. Observability

Every job should provide enough information to reconstruct what happened.

Log structured fields such as:

```text
job_id
clip_id
provider
source_id
requested_start
requested_end
source_duration

download_duration
downloaded_bytes

ffmpeg_duration
output_size

worker_id

retry_count

final_status
failure_reason
```

Do not log:

* credentials
* cookies
* authentication tokens
* signed URLs
* unnecessary personal data

---

# 23. Performance instrumentation

Measure:

```text
resolve_time
download_time
processing_time
validation_time
upload_time
total_time
```

Also measure:

```text
downloaded_bytes
output_bytes
CPU
RAM
disk
```

The goal is to answer:

> How much did it actually cost to produce this clip?

---

# 24. Testing matrix

Test at least:

### Timestamp tests

* start = 0
* end = 1
* maximum clip duration
* start near end
* end exactly at source duration
* start >= end
* negative timestamps

### Media tests

* short video
* long VOD
* audio + video
* video only
* different resolutions
* different codecs
* keyframe-aligned cut
* non-keyframe cut

### Failure tests

* invalid URL
* unavailable video
* provider failure
* network timeout
* FFmpeg failure
* corrupted media
* disk full / save failure
* worker crash (stale job requeued by the sweep)
* duplicate job

---

# 25. Debugging workflow

When a video job fails:

1. Identify provider.
2. Record source URL safely.
3. Resolve metadata independently.
4. Inspect available formats.
5. Inspect HLS/DASH manifest if applicable.
6. Determine requested range.
7. Determine selected format.
8. Reproduce yt-dlp command independently.
9. Reproduce FFmpeg operation independently.
10. Inspect output with ffprobe.
11. Identify failure boundary.
12. Add a regression test.
13. Fix the smallest responsible component.

Do not randomly modify the pipeline until the failure is understood.

---

# 26. Do not over-engineer

Do not introduce:

* Kubernetes
* Kafka
* GPU workers
* distributed media pipelines
* unnecessary transcoding services
* unnecessary microservices
* Redis solely for video processing

The existing:

```text
FastAPI
+
PostgreSQL (job rows as the queue)
+
worker
+
yt-dlp
+
FFmpeg
+
local media folder
```

architecture is sufficient unless measurements prove otherwise.

---

# 27. Definition of Done

A video pipeline change is complete only when:

* unit tests pass
* integration tests pass
* relevant provider tests pass
* failure cases are handled
* resource cleanup is verified
* output media is validated
* idempotency is preserved
* security constraints remain intact
* performance has been measured
* no unnecessary full-source download occurs
* observability is sufficient to diagnose failures

Never declare success based solely on:

"the MP4 was generated."

The clip must be:

correct,
efficient,
safe,
repeatable,
observable,
and production-ready.
