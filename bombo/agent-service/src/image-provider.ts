export interface ImageGenerationRequest {
  referenceImageUrls: string[];
  prompts: string[];
  aspectRatio: "3:4" | "1:1";
  provider: string;
  modelId: string;
  apiKey: string;
  signal?: AbortSignal;
}

export interface ImageProvider {
  readonly providerName: string;
  readonly maxReferenceImages: number;
  generate(request: ImageGenerationRequest, fetchImpl?: typeof fetch): Promise<Buffer[]>;
}

class OpenAIImageProvider implements ImageProvider {
  readonly providerName = "openai";
  readonly maxReferenceImages = 4;

  async generate(req: ImageGenerationRequest, fetchImpl: typeof fetch = fetch): Promise<Buffer[]> {
    validate(req);
    const output: Buffer[] = [];
    for (let index = 0; index < req.prompts.length; index++) {
      const referenceResponse = await fetchImpl(req.referenceImageUrls[index], {signal: req.signal});
      if (!referenceResponse.ok) throw new Error("Reference image could not be read");
      const mime = referenceResponse.headers.get("content-type")?.split(";", 1)[0] || "image/jpeg";
      if (!['image/jpeg', 'image/png', 'image/webp'].includes(mime)) throw new Error("Unsupported reference image format");
      const reference = Buffer.from(await referenceResponse.arrayBuffer());
      if (reference.byteLength > 10 * 1024 * 1024) throw new Error("Reference image exceeds provider limit");
      const form = new FormData();
      form.append("model", req.modelId);
      form.append("prompt", req.prompts[index]);
      form.append("size", req.aspectRatio === "3:4" ? "1024x1536" : "1024x1024");
      form.append("image[]", new Blob([reference], {type: mime}), `reference-${index + 1}.${extension(mime)}`);
      const response = await fetchImpl("https://api.openai.com/v1/images/edits", {
        method: "POST", headers: {Authorization: `Bearer ${req.apiKey}`}, body: form, signal: req.signal,
      });
      if (!response.ok) throw new Error("Image provider rejected the generation request");
      const data = await response.json() as {data?: Array<{b64_json?: string; url?: string}>};
      const item = data.data?.[0];
      if (item?.b64_json) output.push(Buffer.from(item.b64_json, "base64"));
      else if (item?.url) {
        const image = await fetchImpl(item.url, {signal: req.signal});
        if (!image.ok) throw new Error("Generated image could not be downloaded");
        output.push(Buffer.from(await image.arrayBuffer()));
      } else throw new Error("Image provider returned no image");
    }
    return output;
  }
}

class StabilityImageProvider implements ImageProvider {
  readonly providerName = "stability";
  readonly maxReferenceImages = 3;

  async generate(req: ImageGenerationRequest, fetchImpl: typeof fetch = fetch): Promise<Buffer[]> {
    validate(req);
    const output: Buffer[] = [];
    for (let index = 0; index < req.prompts.length; index++) {
      const source = await fetchImpl(req.referenceImageUrls[index], {signal: req.signal});
      if (!source.ok) throw new Error("Reference image could not be read");
      const mime = source.headers.get("content-type")?.split(";", 1)[0] || "image/jpeg";
      if (!['image/jpeg', 'image/png', 'image/webp'].includes(mime)) throw new Error("Unsupported reference image format");
      const bytes = Buffer.from(await source.arrayBuffer());
      if (bytes.byteLength > 10 * 1024 * 1024) throw new Error("Reference image exceeds provider limit");
      const form = new FormData();
      form.append("prompt", req.prompts[index]);
      form.append("output_format", "jpeg");
      form.append("aspect_ratio", req.aspectRatio);
      form.append("image", new Blob([bytes], {type: mime}), `reference-${index + 1}.${extension(mime)}`);
      const response = await fetchImpl("https://api.stability.ai/v2beta/stability-image/generate", {
        method: "POST", headers: {Authorization: `Bearer ${req.apiKey}`}, body: form, signal: req.signal,
      });
      if (!response.ok) throw new Error("Image provider rejected the generation request");
      output.push(Buffer.from(await response.arrayBuffer()));
    }
    return output;
  }
}

function validate(req: ImageGenerationRequest): void {
  if (req.referenceImageUrls.length < 1 || req.referenceImageUrls.length !== req.prompts.length || req.prompts.length > 9)
    throw new Error("Reference image and prompt counts must match");
  if (req.referenceImageUrls.some(url => { try { const parsed = new URL(url); const privateHttp = parsed.protocol === 'http:' && ['localhost', '127.0.0.1', 'minio'].includes(parsed.hostname); return parsed.protocol !== 'https:' && !privateHttp; } catch { return true; } }))
    throw new Error("Invalid reference image URL");
  if (req.prompts.some(prompt => !prompt.trim() || prompt.length > 4000)) throw new Error("Invalid image prompt");
  if (!req.apiKey || !req.modelId) throw new Error("Image provider configuration is missing");
}

function extension(mime: string): string {
  return mime === 'image/png' ? 'png' : mime === 'image/webp' ? 'webp' : 'jpg';
}

const providers = new Map<string, ImageProvider>([
  ["openai", new OpenAIImageProvider()],
  ["stability", new StabilityImageProvider()],
]);

export function getImageProvider(provider: string): ImageProvider {
  const selected = providers.get(provider);
  if (!selected) throw new Error(`Unsupported image provider: ${provider}`);
  return selected;
}

export function getMaxReferenceImages(provider: string): number {
  return providers.get(provider)?.maxReferenceImages ?? 0;
}
