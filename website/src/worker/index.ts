import { Hono } from "hono";
import { cors } from "hono/cors";
import {
  defaultEdition, downloadAddress, editions, type DownloadRequest, type DownloadResponse,
  type DownloadVariable, type Edition, type EditionsResponse,
} from "../lib/download";

const DOWNLOAD_CONFIGURATION = {
  consumer: "XENIX_CONSUMER_DOWNLOAD_URL",
  "consumer-macos-arm64": "XENIX_CONSUMER_MACOS_ARM64_DOWNLOAD_URL",
  "consumer-macos-x86_64": "XENIX_CONSUMER_MACOS_X86_64_DOWNLOAD_URL",
} as const satisfies Record<Edition, DownloadVariable>;

type Env = { DB: D1Database } & Partial<Record<DownloadVariable, string>>;

type DownloadContact =
  | { contact: string; contactType: "email" }
  | { contact: string; contactType: "phone" };

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const CHINA_MAINLAND_PHONE_PATTERN = /^1[3-9]\d{9}$/;

const app = new Hono<{ Bindings: Env }>().basePath("/api");

function parseContact(value: string): DownloadContact | null {
  const contact = value.trim();

  if (EMAIL_PATTERN.test(contact)) {
    return { contact: contact.toLowerCase(), contactType: "email" };
  }

  if (CHINA_MAINLAND_PHONE_PATTERN.test(contact)) {
    return { contact, contactType: "phone" };
  }

  return null;
}

type DownloadTarget = { url: string; preview?: boolean };

function configuredDownload(env: Env, edition: Edition): DownloadTarget | null {
  const key = DOWNLOAD_CONFIGURATION[edition];
  if (env[key]?.trim()) {
    const url = downloadAddress(key, env[key]);
    return url ? { url } : null;
  }
  if (edition === defaultEdition) return null;
  const base = downloadAddress("XENIX_CONSUMER_MAC_PREVIEW_URL", env.XENIX_CONSUMER_MAC_PREVIEW_URL);
  if (!base) return null;
  const arch = edition === "consumer-macos-arm64" ? "arm64" : "x86_64";
  return { url: `${base}/${arch}/Xenix.dmg`, preview: true };
}

function corsOrigin(origin: string): string {
  return origin && URL.canParse(origin) ? origin : "*";
}

type RawDownloadRequest = Record<keyof DownloadRequest, unknown>;

async function readDownloadRequest(request: Request): Promise<RawDownloadRequest> {
  const contentType = request.headers.get("content-type") ?? "";

  if (contentType.includes("application/json")) {
    const body = (await request.json().catch(() => null)) as Partial<RawDownloadRequest> | null;
    return { contact: body?.contact, edition: body?.edition };
  }

  const form = await request.formData().catch(() => null);
  return { contact: form?.get("contact"), edition: form?.get("edition") ?? undefined };
}

function persistDownloadContact(db: D1Database, parsedContact: DownloadContact, request: Request) {
  return db.prepare(
    `INSERT OR IGNORE INTO xenix_download_contacts
      (id, contact, contact_type, created_at, user_agent, cf_country)
     VALUES (?, ?, ?, ?, ?, ?)`,
  )
    .bind(
      crypto.randomUUID(),
      parsedContact.contact,
      parsedContact.contactType,
      new Date().toISOString(),
      request.headers.get("user-agent"),
      request.cf?.country ?? null,
    )
    .run();
}

app.use(
  "*",
  cors({
    origin: corsOrigin,
    allowMethods: ["GET", "POST", "OPTIONS"],
    allowHeaders: ["Content-Type"],
  }),
);

app.get("/health", (c) => {
  const configured = configuredDownload(c.env, defaultEdition) !== null;
  return c.json({
    ok: configured,
    service: "xenix-website-api",
    required: {
      XENIX_CONSUMER_DOWNLOAD_URL: configured,
    },
  }, configured ? 200 : 500);
});

app.get("/xenix/editions", (c) => {
  const available: Edition[] = [];
  const previews: Edition[] = [];
  for (const edition of editions) {
    const target = configuredDownload(c.env, edition);
    if (!target) continue;
    available.push(edition);
    if (target.preview) previews.push(edition);
  }
  return c.json({ editions: available, ...(previews.length ? { previews } : {}) } satisfies EditionsResponse);
});

app.post("/xenix/download", async (c) => {
  const { contact: contactValue, edition = defaultEdition } = await readDownloadRequest(c.req.raw);
  const requested = editions.find((candidate) => candidate === edition);
  if (!requested) {
    return c.json({ ok: false, code: "invalid_edition", message: "请选择有效的版本。" } satisfies DownloadResponse, 400);
  }
  const downloadUrl = configuredDownload(c.env, requested)?.url;
  if (!downloadUrl) {
    return c.json(
      {
        ok: false,
        code: "missing_download_url",
        message: "这个版本暂未开放下载。",
      } satisfies DownloadResponse,
      requested === defaultEdition ? 500 : 404,
    );
  }

  if (typeof contactValue !== "string" || contactValue.trim().length === 0) {
    return c.json(
      { ok: false, code: "missing_contact", message: "请先填写邮箱或手机号。" } satisfies DownloadResponse,
      400,
    );
  }

  const parsedContact = parseContact(contactValue);
  if (!parsedContact) {
    return c.json(
      {
        ok: false,
        code: "invalid_contact",
        message: "请填写有效的邮箱或中国大陆手机号。",
      } satisfies DownloadResponse,
      400,
    );
  }

  try {
    await persistDownloadContact(c.env.DB, parsedContact, c.req.raw);
  } catch (error) {
    console.warn("Failed to save Xenix download contact", error);
    return c.json(
      {
        ok: false,
        code: "download_contact_persist_failed",
        message: "暂时无法准备下载链接，请稍后再试。",
      } satisfies DownloadResponse,
      500,
    );
  }

  return c.json({
    ok: true,
    downloadUrl,
    message: "已获取下载地址，下载将自动开始。",
  } satisfies DownloadResponse);
});

export default app;
