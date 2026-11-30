# Landing assets

## Document search hero

- Implemented in `src/components/landing/DocumentSearchVisual.tsx` and `src/pages/Landing.css`.
- A native SVG illustration of a magnifying glass inspecting academic and dormitory regulations; no generated raster illustration or campus photo is used.
- Document labels and decision numbers come from the first two real documents in the public catalog API. A neutral placeholder is shown before catalog data is available.
- The glass lens and document highlights animate with CSS. Reduced-motion settings keep the illustration static.
- The illustration caption links to the complete supported-document list.
- Gradients and filter IDs are scoped with React `useId`.

## chat-reference-preview.webp

- Captured with Playwright from the glass chat UI on 2026-11-30. The question, answer and cited articles are replayed verbatim from the real chat recorded on 2026-11-21 (no new LLM call); PDF pages and highlight boxes come from the live QD3266 API. Page time, response time and account data are not shown.
- Student question: “Mình mới vào năm nhất, học kỳ đầu có phải tự đăng ký môn không?” The user does not name an article or ask for a specific answer length; the chatbot independently cites Điều 13 and Điều 14.
- Shows the chat answer and original document reference panel for Điều 14 of QĐ 3266/QĐ-ĐHCT, with the relevant text highlighted.
- Screenshot is cropped to the chat and reference area, excluding the account identity and conversation list. The conversation text was not invented or edited, and no UI has been composited into the image. Smaller sizes: `src/assets/landing-preview-{480,640,768}.webp`.
- Encoded as WebP (quality 88); 1300 × 900.

No external image host is required at runtime. Re-capture the product screenshot when the chat/reference layout changes materially.
