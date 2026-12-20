import {fireEvent, render, screen, waitFor} from '@testing-library/react';
import Page from './page';
import {imageApi} from '@/lib/image-api';
import {creatorApi} from '@/lib/creator-api';

jest.mock('@/lib/image-api', () => ({imageApi: jest.fn()}));
jest.mock('@/lib/creator-api', () => ({creatorApi: jest.fn()}));
jest.mock('next/navigation', () => ({useRouter: () => ({push: jest.fn()}), useSearchParams: () => new URLSearchParams('session=22')}));
const image = imageApi as jest.Mock;
const creator = creatorApi as jest.Mock;

beforeEach(() => {
  window.history.replaceState({}, '', '/m/images?session=22');
  jest.clearAllMocks();
  creator.mockResolvedValue({session: {id: 22, account_id: 5}, versions: [
    {id: 9, source: 'user', title: '用户定稿', body: '正文', hashtags: []},
    {id: 8, source: 'agent_original', title: '原稿', body: '正文', hashtags: []},
  ]});
  image.mockResolvedValue({session: {id: 33}});
});

test('creates an image session from a user draft with selected layout', async () => {
  render(<Page/>);
  expect(await screen.findByRole('option', {name: /用户定稿/})).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('图片比例'), {target: {value: '1:1'}});
  fireEvent.change(screen.getByLabelText('图片数量'), {target: {value: '2'}});
  fireEvent.click(screen.getByRole('button', {name: '创建图片工作区'}));
  await waitFor(() => expect(image).toHaveBeenCalledWith('/image-sessions', {
    draft_version_id: 9, aspect_ratio: '1:1', image_count: 2, provider: 'openai', model_id: 'gpt-image-1',
  }));
});
