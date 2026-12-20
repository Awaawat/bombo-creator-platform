import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import Page from './page';import {creatorApi} from '@/lib/creator-api';
const mockRefresh=jest.fn();jest.mock('next/navigation',()=>({useParams:()=>({sessionId:'12'}),useRouter:()=>({refresh:mockRefresh})}));
jest.mock('@/lib/creator-api',()=>({creatorApi:jest.fn()}));const api=creatorApi as jest.Mock;
const versions=[{id:1,source:'agent_original',title:'Agent',body:'不可覆盖',hashtags:['原稿'],parent_version_id:null},{id:2,source:'user',title:'我的',body:'当前稿',hashtags:['当前'],parent_version_id:1},{id:3,source:'user',title:'历史稿',body:'历史内容',hashtags:['历史'],parent_version_id:1}];
beforeEach(()=>{jest.clearAllMocks();api.mockResolvedValue({session:{id:12,head_version_id:2},messages:[],versions})});
test('saving appends a version and conflict preserves edits',async()=>{
 render(<Page/>);expect(await screen.findByDisplayValue('当前稿')).toBeInTheDocument();
 fireEvent.change(screen.getByLabelText('正文'),{target:{value:'我刚修改的故事'}});
 api.mockRejectedValueOnce(Object.assign(new Error('版本已更新'),{status:409}));
 fireEvent.click(screen.getByText('保存为新版本'));
 expect(await screen.findByRole('alert')).toHaveTextContent('版本已更新');expect(screen.getByLabelText('正文')).toHaveValue('我刚修改的故事');
 await waitFor(()=>expect(api).toHaveBeenCalledWith('/writing-sessions/12/versions',{expected_parent_version_id:2,title:'我的',body:'我刚修改的故事',hashtags:['当前']}));
});
test('restoring history creates a new editable draft without media controls',async()=>{
 render(<Page/>);await screen.findByRole('region',{name:'Agent 原稿'});fireEvent.change(screen.getByLabelText('恢复历史版本'),{target:{value:'3'}});
 expect(screen.getByLabelText('正文')).toHaveValue('历史内容');expect(screen.queryByText(/生图|上传图片|排版模板/)).not.toBeInTheDocument();
});
