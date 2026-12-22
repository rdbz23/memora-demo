# Memora

A spaced-repetition study app: flashcards scheduled with SM-2, an AI forge that turns notes, PDFs or a photo of a diagram into cards, AI grading of free-text answers, a split-screen PDF reader, and shared Pomodoro study rooms.

**[Open the live demo](https://rdbz23.github.io/memora-demo/)**: no login, sample cards, runs in the browser with a mocked backend. In English or French.

The full source (Vue 3 front end, 8 Python Lambdas, CDK stack, tests) is private for now. This repo has screenshots of the app running on sample data, the live demo build and a few backend files. Read access is available on request.

## Try this in the demo

1. Start a review and grade a card with `1` to `4`: the buttons preview when SM-2 will show it again.
2. Open the AI Forge to see how notes become cards you can edit before saving.
3. Switch language, light/dark and fantasy/modern from the top of the menu.

## Screenshots

| Dashboard | Study Room |
| :---: | :---: |
| ![Dashboard](media/sanctuary.jpg) | ![Study Room](media/study-room.jpg) |
| **AI Forge** | **Library** |
| ![AI Forge](media/forge.jpg) | ![Library](media/library.jpg) |
| **Chronicles** | **Coworking** |
| ![Chronicles](media/chronicles.jpg) | ![Coworking](media/coworking.jpg) |

## Architecture

```mermaid
flowchart LR
    UI["Vue 3 app<br/>PDFs in IndexedDB"] --> API["API Gateway"]
    API --> L["8 Python Lambdas"]
    L --> DB[("DynamoDB<br/>single table + due-date GSI")]
    L --> G["Gemini API"]
    UI -->|"60 s presigned PUT"| S3[("S3")]
    L -->|"read image, then delete"| S3
```

## Backend in short

- **One DynamoDB table.** The user is the partition key, cards and folders are sort keys, and a due-date GSI returns today's cards in one query.
- **Gemini.** JSON response schemas, and retries with exponential backoff on 429 and 5xx, bounded by the Lambda's remaining time.
- **Uploads.** Images go straight to S3 with a 60-second presigned URL. The key is generated server-side and the Content-Type is signed. The Lambda deletes the image once Gemini has read it.
- **PDFs** never leave the browser (IndexedDB). The front end is Vue 3 + Vite, 88 KB gzipped main bundle.
- **Deployed with AWS CDK.** CDK tests check the table, the GSI, the bucket lifecycle and the API throttling.

## Code to read first

The SM-2 scheduler, then the DynamoDB access layer:

- [`code-highlights/infra/memora_infrastructure_stack.py`](code-highlights/infra/memora_infrastructure_stack.py) — CDK stack
- [`code-highlights/services/dynamo_repo.py`](code-highlights/services/dynamo_repo.py) — single-table access and the due-date query
- [`code-highlights/services/gemini_client.py`](code-highlights/services/gemini_client.py) — Gemini client (flashcards, grading, leech rewrite)
- [`code-highlights/services/sm2_engine.py`](code-highlights/services/sm2_engine.py) — SM-2 scheduler
- [`code-highlights/handlers/presign.py`](code-highlights/handlers/presign.py), [`services/s3_service.py`](code-highlights/services/s3_service.py) — presigned uploads
- [`code-highlights/frontend/documentsDb.js`](code-highlights/frontend/documentsDb.js) — IndexedDB PDF storage
- [`code-highlights/tests/test_memora_infrastructure_stack.py`](code-highlights/tests/test_memora_infrastructure_stack.py) — CDK tests
- [`docs/`](docs/) — the live demo build
