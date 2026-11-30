<!-- BEGIN:nextjs-agent-rules -->

# This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

---

# Clipjoin — hướng dẫn cho agent

Ứng dụng Next.js 16 (App Router) + React 19 + TypeScript strict để **ghép** (2–12 clip) và **cắt** video, xuất MP4 bằng FFmpeg chạy trên máy chủ. Có thể lấy video nguồn từ YouTube qua yt-dlp. Giao diện và thông báo lỗi viết bằng **tiếng Việt**.

## Lệnh

| Mục đích | Lệnh |
| --- | --- |
| Chạy dev (cổng 4001) | `npm run dev` |
| Kiểm tra kiểu | `npm run typecheck` |
| Build production | `npm run build` |

Dự án chưa có test và lint. Sau mỗi thay đổi, ít nhất chạy `npm run typecheck`. Nếu sửa route hoặc trang, chạy thêm `npm run build`. Cần `ffmpeg`/`ffprobe` (≥ 8.0, có `libx264` và `aac`) để thử thật.

## Cấu trúc

```
app/
  page.tsx              Trang Ghép video (client component, useState)
  cat-video/page.tsx    Trang Cắt video + nhập YouTube (client component, useReducer)
  api/merge/route.ts    POST multipart "videos"[] + "format" → MP4
  api/trim/route.ts     POST multipart "video" + "start" + "end" (giây) → MP4
  api/youtube/route.ts  POST JSON { url } → MP4, header X-Video-Title
  layout.tsx, navigation.tsx, theme.tsx (next-themes, data-theme)
  globals.css           Toàn bộ CSS, dùng biến màu cho theme sáng/tối
lib/
  video.ts              Hằng số dùng chung client + server (giới hạn, formats, đuôi tệp)
  video-server.ts       Chỉ dùng trên server: FFmpeg, đọc form có giới hạn, trả tệp
  youtube.ts            youtubeVideoId(): kiểm tra link, dùng ở cả client và server
scripts/import_youtube.py  Nhận JSON qua stdin, in đúng một dòng JSON ra stdout
```

## Ranh giới client/server

- `lib/video.ts` và `lib/youtube.ts` không được import `node:*`, vì trang client import chúng.
- `lib/video-server.ts` chỉ được import từ `app/api/**`. Không import nó vào file có `"use client"`.
- Mọi route xử lý video phải giữ `export const runtime = "nodejs"`.

## Quy ước cho route xử lý video

Cả ba route dùng cùng một khuôn. Tính năng mới cần làm theo đúng khuôn này:

1. **Mỗi route chỉ chạy một job.** Dùng cờ cấp module (`activeJob`/`importing`), trả 503 nếu đang bận và luôn reset cờ trong `finally`. Đây là chủ ý để tránh quá tải CPU và ổ đĩa, không tự bỏ đi.
2. **Đọc input có giới hạn.** Upload đi qua `readVideoForm()` (chặn theo `Content-Length` và theo số byte nhận thật). JSON nhỏ thì đọc bằng reader có giới hạn như route YouTube. Không gọi `request.formData()` trực tiếp.
3. **Kiểm tra lại mọi thứ trên server.** Số tệp, kích thước, `format` (`Object.hasOwn(formats, …)`), mốc thời gian, ID YouTube. Client cũng kiểm tra nhưng chỉ để báo lỗi sớm cho người dùng.
4. **Thư mục tạm riêng cho mỗi request.** Tạo bằng `mkdtemp(join(tmpdir(), "clipjoin-…"))`. Trả kết quả bằng `downloadVideo()`, hàm này xóa thư mục khi stream đóng. Đặt `streaming = true` ngay sau đó. `finally` chỉ xóa thư mục khi `!streaming`.
5. **Gọi FFmpeg an toàn.** Dùng `execute(ffmpeg|ffprobe, [mảng tham số], { signal, timeout })`. Không dùng shell, không nối chuỗi lệnh. Luôn đặt `...inputOptions` (whitelist protocol/format) trước `-i` khi đọc tệp người dùng tải lên. Luôn truyền `request.signal` để hủy job khi client ngắt kết nối.
6. **Lỗi.** Trả về bằng `fail(message, status)` với thông báo tiếng Việt cho người dùng. Lỗi `ENOENT` nghĩa là thiếu tệp thực thi, trả 503. Bỏ qua `console.error` khi `request.signal.aborted`.
7. **Thông số đầu ra cố định:** H.264 `libx264 -preset veryfast -crf 22 -pix_fmt yuv420p`, AAC, `+faststart`. Route ghép thêm 30 fps, 48 kHz stereo và chèn âm thanh im lặng khi clip không có tiếng. Nếu đổi thông số thì cập nhật README.

## Hợp đồng với script YouTube

- Node ghi vào stdin: `{ url, directory, maxBytes, ffmpeg, node }`. Script ghi `directory/source.mp4` và in `{ title }` hoặc `{ error }`.
- Mã lỗi `dependency | size | live | timeout | download` phải khớp với bảng `messages` trong `app/api/youtube/route.ts`. Thêm mã mới thì sửa cả hai nơi.
- Tiến trình con chạy `detached` để có thể kill cả nhóm process (yt-dlp sinh ra ffmpeg). Giữ nguyên `stopDownload()` và timeout 10 phút.
- Python chạy bằng `YOUTUBE_PYTHON_PATH` (venv ở `.tools/youtube-env`). Phiên bản yt-dlp được ghim trong `scripts/requirements-youtube.txt`.

## Quy ước phía client

- Mỗi `URL.createObjectURL` phải được thêm vào ref `urls` và được revoke khi thay thế, xóa hoặc unmount (`release`/`releaseUrl`). Không để rò rỉ blob URL vì tệp video có thể lớn tới 1 GB.
- Request dài (trim, YouTube) dùng `AbortController` lưu trong `request` ref. Không gửi request mới khi request cũ chưa xong. Abort khi unmount.
- Thay đổi input (thứ tự clip, định dạng, mốc cắt) phải xóa kết quả cũ (`resetResult`, action `rangeChanged`).
- Trang cắt dùng reducer với action đặt tên ở thì quá khứ (`sourceSelected`, `exportFailed`…). Thêm state mới thì thêm vào `TrimState`/`TrimAction`, không thêm `useState` lẻ.
- Icon lấy từ `lucide-react`. Giữ các thuộc tính truy cập đang có: `aria-label`, `role="alert"`/`role="status"`, `aria-current`, `aria-pressed`.

## CSS và theme

- Màu chỉ dùng biến CSS trong `:root` (theme tối mặc định) và `:root[data-theme="light"]`. Thêm màu mới thì khai báo ở **cả hai** khối. Không hard-code mã màu trong rule.
- Không thêm thư viện CSS hoặc UI. Viết class thường trong `globals.css`.

## Nguyên tắc tối ưu mã

- **Một nguồn sự thật.** Giới hạn và định dạng lấy từ `lib/video.ts` (`MAX_CLIPS`, `MAX_BYTES`, `MAX_UPLOAD_LABEL`, `VIDEO_EXTENSION`, `formats`). Không viết cứng "12" hay "1 GB" vào chuỗi. Hiện còn hai chỗ viết cứng cần sửa: thông báo trong `app/api/merge/route.ts` và `addFiles` trong `app/page.tsx`.
- **Đưa phần lặp vào `lib/video-server.ts`.** Nếu một route mới lặp lại khuôn lock → mkdtemp → xử lý → `downloadVideo` → dọn dẹp, hoặc lặp lại việc gọi ffprobe và parse JSON, hãy tách thành helper dùng chung thay vì sao chép thêm lần thứ tư.
- **Giữ xử lý tuần tự và theo stream.** Ghi upload ra đĩa bằng `saveVideo()` (stream), xóa input ngay sau khi encode xong từng clip, ghép bằng concat demuxer `-c copy`. Không đọc cả tệp vào bộ nhớ trên server và không encode song song nhiều clip.
- **Hạn chế thêm dependency.** Phiên bản trong `package.json` đang được ghim. Chỉ thêm gói khi thật sự cần và dùng `npm install` để cập nhật `package-lock.json`.
- **Thay đổi nhỏ, đúng phạm vi.** Không đổi tên thành phần công khai (tên trường form, đường dẫn API, header `X-Video-Title`) vì client và server phụ thuộc lẫn nhau.
- Viết chú thích chỉ khi lý do không hiển nhiên từ mã, như các chú thích hiện có về giữ tệp khi stream và giới hạn JSON.

## Không commit

`.env.local`, `.tools/`, `__pycache__/`, `.next/` và database của `.codegraph/` (chỉ `.codegraph/.gitignore` được lưu trong Git).
