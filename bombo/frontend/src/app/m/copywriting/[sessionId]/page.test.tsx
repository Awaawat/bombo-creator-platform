import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import Page from './page';
import { creatorApi } from '@/lib/creator-api';
const mockPush=jest.fn();
jest.mock('next/navigation',()=>({useParams:()=>({sessionId:'12'}),useRouter:()=>({push:mockPush})}));
jest.mock('@/lib/creator-api',()=>({creatorApi:jest.fn()}));
const api = creatorApi as jest.Mock;
const detail={session:{id:12,idea:'我的故事',skill_snapshot:{name:'人物'}},versions:[],messages:[
  {id:2,role:'user',state:'complete',text:'改开头'},
  {id:3,role:'assistant',state:'complete',text:JSON.stringify({title:'故事标题',body:'故事正文',hashtags:['收纳']})}
]};
beforeEach(()=>{jest.clearAllMocks();api.mockResolvedValue(detail)});
test('only explicitly selected draft opens workbench',async()=>{
  render(<Page/>);expect(await screen.findByText('故事正文')).toBeVisible();
  expect(api).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText('复制到工作区'));
  await waitFor(()=>expect(mockPush).toHaveBeenCalledWith('/m/copywriting/12/workbench'));
  expect(api).toHaveBeenCalledWith('/writing-sessions/12/accept',{agent_message_id:3});
});
test('retry ambiguous failures with unchanged UUID and preserve instructions',async()=>{
  const uuid = jest.spyOn(crypto, 'randomUUID').mockReturnValueOnce('11111111-1111-4111-8111-111111111111');
  api.mockResolvedValueOnce(detail).mockRejectedValueOnce(new Error('网络中断'));
  render(<Page/>); const input=await screen.findByLabelText('本轮要求');
  fireEvent.change(input,{target:{value:'改结尾'}});fireEvent.click(screen.getByText('发送'));
  expect(await screen.findByRole('alert')).toHaveTextContent('网络中断');expect(input).toHaveValue('改结尾');
  fireEvent.click(screen.getByText('发送'));
  await waitFor(()=>expect(input).toHaveValue(''));
  expect(api.mock.calls[2]).toEqual(api.mock.calls[1]);
  expect(uuid).toHaveBeenCalledTimes(1);
  uuid.mockRestore();
});
