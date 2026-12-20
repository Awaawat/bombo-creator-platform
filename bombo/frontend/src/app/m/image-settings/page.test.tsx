import {fireEvent, render, screen, waitFor} from '@testing-library/react';
import Page from './page';
import {imageApi} from '@/lib/image-api';

jest.mock('@/lib/image-api', () => ({imageApi: jest.fn()}));
const api = imageApi as jest.Mock;

beforeEach(() => { jest.clearAllMocks(); api.mockResolvedValue({credentials: []}); });

test('saves an image provider key without rendering the key back', async () => {
  render(<Page/>);
  fireEvent.change(await screen.findByLabelText('API Key'), {target: {value: 'secret-key'} });
  fireEvent.click(screen.getByRole('button', {name: '保存图像模型设置'}));
  await waitFor(() => expect(api).toHaveBeenCalledWith('/settings/api-credentials', {provider: 'openai', api_key: 'secret-key', model_id: 'gpt-image-1'}, 'PUT'));
  expect(await screen.findByRole('status')).toHaveTextContent('已保存');
  expect(screen.queryByText('secret-key')).not.toBeInTheDocument();
});
