/** 客户端和下载服务共同使用的版本标识与返回值。旧客户端省略版本时下载自部署版。 */
export const editions = ["self-hosted", "consumer", "headless"] as const;
export type Edition = (typeof editions)[number];
export const defaultEdition: Edition = "self-hosted";

export type EditionsResponse = { editions: Edition[] };
export type DownloadRequest = { contact: string; edition?: Edition };
export type DownloadResponse =
  | { ok: true; downloadUrl: string; message: string }
  | {
      ok: false;
      message: string;
      code:
        | "invalid_edition"
        | "missing_download_url"
        | "missing_contact"
        | "invalid_contact"
        | "download_contact_persist_failed";
    };
