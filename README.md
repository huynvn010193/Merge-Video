# Clipjoin

Ứng dụng Next.js App Router và TypeScript để ghép nhiều clip hoặc cắt một đoạn video và xuất ra MP4. Menu Ghép video hỗ trợ 2–12 tệp MP4, MOV, WebM, MKV, AVI hoặc M4V với tổng dung lượng tối đa 1 GB.

## Chạy trên máy

Cần Node.js 20.9 trở lên và FFmpeg 8.0 trở lên. Đảm bảo cả `ffmpeg` và `ffprobe` nằm trong PATH, với bộ mã hóa `libx264` và `aac` khả dụng. Trên macOS có thể cài bằng `brew install ffmpeg`.

```bash
npm ci
npm run dev
```

Mở [http://localhost:4001](http://localhost:4001), thêm video, dùng các nút mũi tên để đổi thứ tự, chọn tỉ lệ khung hình rồi bấm **Ghép video**. Bấm **Tải video MP4** khi hoàn tất.

Nếu FFmpeg nằm ngoài PATH, đặt `FFMPEG_PATH` và `FFPROBE_PATH` thành đường dẫn tuyệt đối tới các tệp thực thi trong `.env.local`.

Trong menu **Cắt video**, chọn một tệp tối đa 1 GB, nhập mốc bắt đầu và kết thúc theo giây hoặc lấy vị trí đang phát. Bấm **Xem đoạn** để nghe và xem trước, rồi bấm **Cắt và xuất MP4**. Có thể tải tệp kết quả về và đưa vào menu **Ghép video**.

## YouTube với Python Runtime

Phần YouTube là WSGI API chạy trực tiếp bằng Python Runtime của Vercel. `api/youtube.py` phục vụ `POST /api/youtube`, nhận JSON `{ "url": "https://www.youtube.com/watch?v=..." }`, trả MP4 và header `X-Video-Title`. Lỗi trả JSON `{ "error": "Thông báo tiếng Việt" }`. `GET /api/health` báo phiên bản Python, yt-dlp, tình trạng phụ thuộc và giới hạn xử lý.

`requirements.txt` ghim yt-dlp, certifi và PyAV. PyAV sao chép các gói hình/tiếng H.264/AAC vào MP4 trong tiến trình Python. Luồng YouTube gọi Python qua HTTP, không phụ thuộc `YOUTUBE_PYTHON_PATH`, executable FFmpeg hoặc subprocess Node.js.

### Chạy local

Dùng Python 3.12 theo `.python-version` và cài phụ thuộc.

```bash
python3 -m pip install -r requirements.txt
npm ci
```

Có thể dùng môi trường Python riêng cho local và kích hoạt môi trường đó trước khi chạy lệnh. Production dùng Python Runtime do Vercel quản lý.

Mở hai terminal ở thư mục gốc.

```bash
# Terminal 1
npm run dev:python

# Terminal 2
npm run dev
```

Python API chỉ lắng nghe loopback ở cổng 4002. Next.js ở cổng 4001 chuyển tiếp `/api/youtube` và `/api/health` qua HTTP bằng rewrites dành cho local. Có thể kiểm tra bằng `curl http://localhost:4001/api/health`, rồi mở menu **Cắt video**, dán link, bấm **Lấy video** và chọn mốc cắt như trước.

```bash
python3 -m unittest discover -s tests -v
npm run typecheck
npm run build
```

### Cấu hình Vercel Hobby

1. Dùng cùng repository, project và Root Directory là thư mục gốc. Giữ Framework Preset **Next.js**. `vercel.json` khai báo Python Functions trong `api/`, `.python-version` chọn Python 3.12 và Vercel cài `requirements.txt`.
2. Xóa biến `YOUTUBE_PYTHON_PATH` cũ trong Vercel. Luồng YouTube mới tự chạy bằng Python Runtime. Các biến `FFMPEG_PATH`/`FFPROBE_PATH` còn dành cho route cắt/ghép server đang có.
3. Bật **Fluid Compute** để dùng thời lượng tối đa 300 giây của Hobby. Function YouTube được cấu hình 300 giây, health check 10 giây.
4. Sau khi người quản lý cho phép deploy, kiểm tra `https://<domain>/api/health` trả `status: "ok"`, rồi thử một video công khai ngắn. Kiểm tra Logs của Python Function nếu YouTube chặn tải.

Rewrites local được tắt khi `VERCEL=1`, để Vercel phục vụ trực tiếp hai Python endpoints. Không cần dịch vụ lưu trữ hay máy chủ bên ngoài.

### Khi YouTube yêu cầu xác minh trên Vercel

Phiên bản yt-dlp được ghim hiện tại là **2026.12.12**. Sau khi được phép deploy, mở `/api/health` và kiểm tra trường `ytDlp` đúng phiên bản này để xác nhận bản mới đã lên server.

Trong Vercel Logs, lọc request `POST /api/youtube` của môi trường Production, rồi tìm `yt-dlp extraction failed`. Log ghi phiên bản yt-dlp, Python và thông báo lỗi gốc đã ẩn URL, bao gồm các tham số tải có chữ ký. Không đưa cookie hoặc token đăng nhập vào log hay repository.

Nếu lỗi chứa `not a bot` hoặc `unusual traffic`, YouTube đang yêu cầu xác minh đối với kết nối từ máy chủ. Health check thành công chỉ xác nhận Python và các phụ thuộc khởi tạo được. Nâng yt-dlp giúp cập nhật extractor nhưng không bảo đảm giải quyết hạn chế truy cập hoặc uy tín IP từ phía YouTube. API trả HTTP 422 với JSON `{ "error": "…" }` và hướng dẫn chọn tệp từ máy; không tự thử lại khi bị yêu cầu xác minh.

Với Vercel Hobby, giữ chức năng nhập link ở mức phụ thuộc quyền truy cập mà YouTube cho phép. Để có nguồn video ổn định, dùng tệp gốc của bạn hoặc tải video của chính bạn bằng YouTube Studio/Google Takeout, rồi chọn tệp trong ứng dụng. Có thể chạy ứng dụng local để xử lý tệp lớn; route upload cắt/ghép hiện tại trên Vercel vẫn chịu giới hạn request của Functions. Không dùng proxy xoay IP, cookie tài khoản hoặc giải pháp vượt xác minh để khắc phục lỗi này.

- [Các lỗi YouTube đã biết của yt-dlp](https://github.com/yt-dlp/yt-dlp/issues/3766)
- [Phiên bản yt-dlp 2026.12.12](https://github.com/yt-dlp/yt-dlp/releases/tag/2026.12.12)
- [Tải video của chính bạn từ YouTube](https://support.google.com/youtube/answer/56100?hl=en)

### Giới hạn và bảo vệ

- `youtube.config.json` là nguồn giới hạn chung cho Python và giao diện. Mặc định YouTube tối đa **128 MiB**, độ phân giải **1080p**, ngân sách toàn bộ công việc **240 giây**. Đây là mức ứng dụng chọn để dành chỗ cho hai luồng tải về và tệp MP4 trong vùng tạm. Upload tệp local vẫn lấy giới hạn từ `lib/video.ts`.
- Tệp tải và mux tuần tự vào thư mục tạm riêng. Tổng byte nhận thật của các luồng được kiểm tra, kể cả khi thiếu `Content-Length`. Tệp kết quả trả theo từng chunk, với độ dài đầy đủ để trình duyệt phát hiện stream bị cắt ngang. Iterator đóng sẽ xóa thư mục và giải phóng lock, kể cả khi client ngắt kết nối. Lock bảo vệ mỗi instance Python.
- API chỉ nhận JSON tối đa 4 KiB và một link YouTube/Shorts hợp lệ. URL được chuẩn hóa thành một video, bỏ playlist và tham số ngoài ID. Mọi truy cập mạng của extractor và tải media dùng HTTPS với allowlist hostname, kiểm tra từng redirect, từ chối địa chỉ DNS nội bộ/private và kết nối trực tiếp tới IP đã kiểm tra để ngăn DNS rebinding. Proxy từ biến môi trường bị vô hiệu hóa.
- yt-dlp chạy với JavaScript runtimes và remote components tắt. Một số video có challenge chữ ký, yêu cầu đăng nhập, giới hạn vùng hoặc IP datacenter bị chặn có thể không tải được. API báo lỗi rõ ràng, cho phép thử video khác hoặc chọn tệp từ máy.
- Gói Hobby có giới hạn thời gian, RAM và dung lượng request. Video lớn tới 1–5 GB vượt phạm vi API YouTube này. Streaming response vẫn chịu giới hạn thời gian chạy.
- Repository hiện chưa chứa FFmpeg.wasm. `/api/trim` và `/api/merge` đang dùng FFmpeg executable trên server. Refactor này xử lý phần YouTube. Để cắt/ghép trực tiếp trên Vercel Hobby với tệp lớn cần chuyển phần đó sang xử lý phía trình duyệt trong một thay đổi riêng.

Tài liệu chính thức được dùng cho cấu hình và các giới hạn.

- [Python Runtime và phụ thuộc](https://vercel.com/docs/functions/runtimes/python)
- [Python Functions trong thư mục api](https://vercel.com/docs/functions/runtimes/python/api-directory)
- [Streaming responses](https://vercel.com/docs/functions/streaming-functions)
- [Giới hạn Functions](https://vercel.com/docs/functions/limitations)

## Xử lý video

Route `POST /api/merge` chạy trên Node.js và gọi FFmpeg trên máy chủ. Video đầu ra dùng H.264 và AAC ở 30 fps. Mỗi clip được giữ tỉ lệ gốc và thêm viền đen nếu cần để vừa khung. Các clip không có âm thanh được bổ sung phần im lặng. Tệp tạm được xóa sau khi phản hồi hoàn tất hoặc khi xử lý lỗi.

Route `POST /api/trim` dùng cùng FFmpeg để xuất đoạn đã chọn, giữ kích thước khung hình gốc với tối đa một pixel đệm ở cạnh lẻ để tương thích H.264.

Dùng `npm run build` rồi `npm start` để chạy bản production trên máy có FFmpeg.

## Codegraph trên máy khác

Sau khi clone dự án, cài Codegraph và tạo lại chỉ mục tại thư mục gốc.

```bash
npm install -g @colbymchenry/codegraph@1.6.1
codegraph index .
codegraph status .
```

Để kết nối Codegraph với Codex trên máy đó, chạy `codegraph install --target codex --location global` rồi mở lại Codex. Khi mã nguồn thay đổi, có thể cập nhật chỉ mục bằng `codegraph sync .`.

Tệp `.codegraph/.gitignore` được lưu trong Git. Database và các tệp chạy nền được tạo riêng trên từng máy. Cài các phụ thuộc ứng dụng và cấu hình lại `.env.local` theo các phần phía trên để chạy Clipjoin.
