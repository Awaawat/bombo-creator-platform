import {fireEvent, render, screen, waitFor} from '@testing-library/react';
import Page from './page';
import {imageApi, uploadImageFiles} from '@/lib/image-api';

jest.mock('@/lib/image-api', () => ({imageApi: jest.fn(), uploadImageFiles: jest.fn(), imageAssetUrl: (id: number) => `/api/creator/image-assets/${id}/content`}));
jest.mock('next/navigation', () => ({useParams: () => ({sessionId: '33'})}));
const api = imageApi as jest.Mock;
const upload = uploadImageFiles as jest.Mock;

beforeEach(() => {
  jest.clearAllMocks();
  api.mockImplementation((path: string) => path.includes('/tasks/')
    ? Promise.resolve({status: 'complete', generated_asset_ids: [101]})
    : Promise.resolve({session: {id: 33, draft_version_id: 9, aspect_ratio: '3:4', image_count: 1, status: 'active', provider: 'openai', model_id: 'gpt-image-1'}, assets: [{id: 7, asset_type: 'reference', ref_index: 1}] }));
  upload.mockResolvedValue({assets: [{id: 7, asset_type: 'reference', ref_index: 1}]});
});

test('uploads a reference image and submits one prompt for generation', async () => {
  render(<Page/>);
  expect(await screen.findByText('上传视觉参考图')).toBeInTheDocument();
  const file = new File([new Uint8Array([255,216,255])], 'ref.jpg', {type: 'image/jpeg'});
  fireEvent.change(screen.getByLabelText('参考图'), {target: {files: [file]}});
  fireEvent.click(screen.getByRole('button', {name: '上传参考图'}));
  await waitFor(() => expect(upload).toHaveBeenCalledWith('/image-sessions/33/reference-images', [file]));
  fireEvent.change(screen.getByLabelText('第 1 张图片描述'), {target: {value: '明亮的桌面构图'}});
  fireEvent.click(screen.getByRole('button', {name: '开始生成'}));
  await waitFor(() => expect(api).toHaveBeenCalledWith('/image-sessions/33/generate', expect.objectContaining({prompts: ['明亮的桌面构图']})));
});

test('restores a running task after refresh without submitting a new generation', async () => {
  api.mockImplementation((path: string) => {
    if (path === '/image-sessions/33/tasks/active') {
      return Promise.resolve({task: {client_task_id: 'running-task-1', prompt_set: [{prompt: '恢复后的图片描述'}]}});
    }
    if (path === '/image-sessions/33/tasks/running-task-1') {
      return Promise.resolve({status: 'running'});
    }
    return Promise.resolve({session: {id: 33, draft_version_id: 9, aspect_ratio: '3:4', image_count: 1, status: 'active', provider: 'openai', model_id: 'gpt-image-1'}, assets: [{id: 7, asset_type: 'reference', ref_index: 1}] });
  });

  render(<Page/>);

  expect(await screen.findByDisplayValue('恢复后的图片描述')).toBeInTheDocument();
  expect(screen.getByRole('status')).toHaveTextContent('已恢复正在运行的图片任务。');
  expect(screen.getByRole('button', {name: '生成中…'})).toBeDisabled();
  expect(api).not.toHaveBeenCalledWith('/image-sessions/33/generate', expect.anything());
});
