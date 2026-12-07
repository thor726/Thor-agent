# RetainDB Memory Provider

Cloud memory API with hybrid search (Vector + BM25 + Reranking) and 6 memory types.

## Requirements

- RetainDB account ($20/month) from [retaindb.com](https://www.retaindb.com)
- `requests` is part of Thor's core dependencies; no separate SDK install is needed. For damaged dependencies, use `thor pm repair` and restart Thor.

## Setup

```bash
thor memory setup    # select "retaindb"
```

Or manually:
```bash
thor config set memory.provider retaindb
echo "RETAINDB_API_KEY=your-key" >> ~/.thor/.env
```

## Config

All config via environment variables in `.env`:

| Env Var | Default | Description |
|---------|---------|-------------|
| `RETAINDB_API_KEY` | (required) | API key |
| `RETAINDB_BASE_URL` | `https://api.retaindb.com` | API endpoint |
| `RETAINDB_PROJECT` | auto (profile-scoped) | Project identifier |

## Tools

| Tool | Description |
|------|-------------|
| `retaindb_profile` | User's stable profile |
| `retaindb_search` | Semantic search |
| `retaindb_context` | Task-relevant context |
| `retaindb_remember` | Store a fact with type + importance |
| `retaindb_forget` | Delete a memory by ID |
| `retaindb_upload_file` | Upload a file to the shared file store |
| `retaindb_list_files` | List files in the shared file store |
| `retaindb_read_file` | Read a stored file by ID |
| `retaindb_ingest_file` | Chunk, embed, and extract memories from a stored file |
| `retaindb_delete_file` | Delete a stored file by ID |
