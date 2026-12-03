import { expect,it,vi } from 'vitest'
import { mount,flushPromises } from '@vue/test-utils'
import ConfigPage from './ConfigPage.vue'
import { api } from '@/api'
import { i18n,setLocale } from '@/i18n'
vi.mock('@/api',()=>({api:{configs:vi.fn(),enums:vi.fn(),generationCapabilities:vi.fn(),updateConfig:vi.fn()}}))
it('renders retained models after all settings dependencies load and switches categories',async()=>{
  setLocale('zh')
  vi.mocked(api.configs).mockResolvedValue({code:0,message:'ok',data:{items:[
    {id:1,name:'现有文本模型',task_type:7,task_types:[7],model:'chat',api_protocol:'openai_compatible',is_active:true,concurrency:1,supports_json_output:true,pricing:{type:'text',currency:'CNY',input_price_per_1m:2,output_price_per_1m:8,discount:0.5},created_at:'',updated_at:''},
    {id:2,name:'现有视频模型',task_type:4,task_types:[4],model:'video',api_protocol:'volcengine_ark',video_model_type:'seedance_2_mini',is_active:true,concurrency:1,supports_json_output:false,created_at:'',updated_at:''},
  ],pagination:{total:2,page:1,page_size:100,pages:1}}})
  vi.mocked(api.enums).mockResolvedValue({code:0,message:'ok',data:{task_status:[],asset_type:[],image_source:[],workflow_status:[],ai_task_type:[{value:7,label:'文本'},{value:4,label:'视频'}],video_model_type:[{value:'seedance_2_mini',label:'Mini'}],image_model_type:[]}})
  vi.mocked(api.generationCapabilities).mockResolvedValue({code:0,message:'ok',data:{image:{},video:{seedance_2_mini:['480p']}}})
  const wrapper=mount(ConfigPage,{global:{plugins:[i18n]}});await flushPromises()
  expect(wrapper.text()).toContain('现有文本模型')
  expect(wrapper.get('table caption').text()).toBe('模型配置列表')
  const row=wrapper.get('tbody tr')
  expect(row.text()).toContain('5 折')
  expect(row.get('.config-prices').text()).toContain('输入单价')
  expect(row.get('.config-prices .unit-price strong').text()).toContain('¥1.00')
  expect(row.get('.config-prices del').text()).toContain('¥2.00')
  expect(row.findAll('.status-badge')).toHaveLength(1)
  expect(row.find('button[aria-label="编辑配置"]').exists()).toBe(true)
  expect(row.find('button[aria-label="删除配置"]').exists()).toBe(true)
  await wrapper.findAll('.model-category-card').find(button=>button.text().includes('视频模型'))!.trigger('click')
  expect(wrapper.text()).toContain('现有视频模型')
  expect(api.configs).toHaveBeenCalledOnce();expect(api.enums).toHaveBeenCalledOnce();expect(api.generationCapabilities).toHaveBeenCalledOnce()
  wrapper.unmount()
})

it('saves suggested or custom reasoning values without restricting provider levels', async () => {
  setLocale('zh')
  vi.clearAllMocks()
  vi.mocked(api.configs).mockResolvedValue({code:0,message:'',data:{items:[
    {id:1,name:'推理模型',task_type:7,task_types:[7],model:'chat',api_protocol:'openai_compatible',is_active:true,
      processing_options:{schema_in_prompt:true,input_modalities:['text','image']},
      concurrency:1,supports_json_output:true,thinking:'enabled',reasoning_effort:null,
      base_url:'https://vendor.invalid',api_key:'fixture',pricing:{type:'text',currency:'CNY',input_price_per_1m:1,output_price_per_1m:2},created_at:'',updated_at:''},
  ],pagination:{total:1,page:1,page_size:100,pages:1}}})
  vi.mocked(api.updateConfig).mockResolvedValue({data:{}} as never)
  const wrapper=mount(ConfigPage,{global:{plugins:[i18n]}})
  try {
    await flushPromises()
    await wrapper.get('[aria-label="编辑配置"]').trigger('click')
    await flushPromises()
    const form=document.body.querySelector<HTMLFormElement>('form.model-modal')!
    const thinking=form.querySelector<HTMLInputElement>('[name="model-thinking"]')!
    const effort=form.querySelector<HTMLInputElement>('[name="model-reasoning-effort"]')!
    const schema = form.querySelector<HTMLInputElement>('[name="schema_in_prompt"]')!
    expect(schema.checked).toBe(true)
    schema.click()
    expect(thinking.value).toBe('enabled')
    thinking.value='low';thinking.dispatchEvent(new Event('input',{bubbles:true}))
    effort.value='provider-level';effort.dispatchEvent(new Event('input',{bubbles:true}))
    form.dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}))
    await flushPromises()
    expect(api.updateConfig).toHaveBeenCalledWith(1,expect.objectContaining({thinking:'low',reasoning_effort:'provider-level',
      processing_options:{input_modalities:['text','image'],schema_in_prompt:undefined}}))
  } finally { wrapper.unmount() }
})

it('keeps the next model editable when the previous dialog delivers a late close event', async () => {
  setLocale('zh')
  vi.clearAllMocks()
  const items = [1, 2].map(id => ({
    id, name: '模型 ' + id, model: 'chat-' + id, api_protocol: 'openai_compatible' as const,
    base_url: 'https://fixture.invalid', api_key: 'fixture', task_type: 7, task_types: [7],
    concurrency: 1, is_active: true, supports_json_output: true, created_at: '', updated_at: '',
  }))
  vi.mocked(api.configs).mockResolvedValue({code: 0, message: '', data: {
    items, pagination: {total: 2, page: 1, page_size: 100, pages: 1},
  }})
  vi.mocked(api.enums).mockResolvedValue({code: 0, message: '', data: {
    task_status: [], asset_type: [], image_source: [], workflow_status: [],
    ai_task_type: [{value: 7, label: '文本'}], video_model_type: [], image_model_type: [],
  }})
  vi.mocked(api.generationCapabilities).mockResolvedValue({code: 0, message: '', data: {image: {}, video: {}}})
  vi.mocked(api.updateConfig).mockResolvedValue({code: 0, message: '', data: items[0]!})

  const wrapper = mount(ConfigPage, {global: {plugins: [i18n]}})
  const currentDialog = () => document.querySelector<HTMLDialogElement>('dialog.model-editor-dialog[open]')
  try {
    await flushPromises()
    await wrapper.findAll('[aria-label="编辑配置"]')[0]!.trigger('click')
    await flushPromises()
    const previous = currentDialog()!
    previous.querySelector('form')!.requestSubmit()
    await flushPromises()
    expect(api.updateConfig).toHaveBeenCalledWith(1, expect.objectContaining({model: 'chat-1'}))
    expect(currentDialog()).toBeNull()

    await wrapper.findAll('[aria-label="编辑配置"]')[1]!.trigger('click')
    await flushPromises()
    previous.dispatchEvent(new Event('close'))
    await flushPromises()
    const next = currentDialog()!
    expect(next?.querySelector<HTMLInputElement>('[name="model-config-name"]')?.value).toBe('模型 2')
    next.querySelector('form')!.requestSubmit()
    await flushPromises()
    expect(api.updateConfig).toHaveBeenLastCalledWith(2, expect.objectContaining({model: 'chat-2'}))
  } finally { wrapper.unmount() }
})
