import {downloadImageZip, imageApi, loadImageAsset, uploadImageFiles, type ImageSessionDetail} from './image-api';

describe('image API client', () => {
  beforeEach(() => {
    localStorage.setItem('bombo_token', 'test-token');
    jest.restoreAllMocks();
  });

  test('sends JSON requests with creator auth and returns image session data', async () => {
    const detail: ImageSessionDetail = {
      session: {id: 7, draft_version_id: 3, aspect_ratio: '3:4', image_count: 2, status: 'active', provider: 'openai', model_id: 'gpt-image-1'},
      assets: [],
    };
    global.fetch = jest.fn().mockResolvedValue({ok: true, json: async () => detail} as Response);
    await expect(imageApi<ImageSessionDetail>('/image-sessions/7')).resolves.toEqual(detail);
    const [url, options] = (global.fetch as jest.Mock).mock.calls[0];
    expect(url).toBe('/api/creator/image-sessions/7');
    expect(options.method).toBe('GET');
    expect(options.headers).toEqual({Authorization: 'Bearer test-token'});
  });

  test('loads protected image bytes and downloads protected ZIP with the user token', async () => {
    const blob = new Blob(['image-bytes']);
    URL.createObjectURL = jest.fn().mockReturnValue('blob:test-url');
    URL.revokeObjectURL = jest.fn();
    global.fetch = jest.fn().mockResolvedValue({ok: true, blob: async () => blob} as Response);
    const objectUrl = await loadImageAsset(15);
    expect(objectUrl).toContain('blob:');
    await downloadImageZip('7');
    const calls = (global.fetch as jest.Mock).mock.calls;
    expect(calls[0][0]).toBe('/api/creator/image-assets/15/content');
    expect(calls[1][0]).toBe('/api/creator/image-sessions/7/export');
    expect(calls.every(([, options]) => options.headers.Authorization === 'Bearer test-token')).toBe(true);
  });

  test('uploads files as multipart without overriding the browser boundary', async () => {
    global.fetch = jest.fn().mockResolvedValue({ok: true, json: async () => ({assets: []})} as Response);
    const file = new File([new Uint8Array([255, 216, 255])], 'reference.jpg', {type: 'image/jpeg'});
    await uploadImageFiles('/image-sessions/7/reference-images', [file]);
    const [, options] = (fetch as jest.Mock).mock.calls[0];
    expect(options.headers).toEqual({Authorization: 'Bearer test-token'});
    expect(options.body.constructor.name).toBe('FormData');
    const uploaded = (options.body as FormData).get('files') as File;
    expect(uploaded.name).toBe('reference.jpg');
    expect(uploaded.type).toBe('image/jpeg');
  });
});
