// SPDX-License-Identifier: Elastic-2.0
import { expect, test } from '@playwright/test';

test('EE quotes the selected operation, source and model without submitting; CE hides quotes', async ({page}) => {
  const quotes: {operation: string; model_id: string; source_url: string}[] = [];
  const submissions: string[] = [];
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/models')) return route.fulfill({json:{ok:true,data:[
      {id:'first',label:'First'}, {id:'second',label:'Second'},
    ]}});
    if (path.endsWith('/quote')) {
      const body = route.request().postDataJSON();
      quotes.push(body);
      if (body.model_id === 'second') return route.fulfill({status:409,json:{detail:'No quote'}});
      const cost = body.operation !== 'separation' ? 5 : body.source_url.endsWith('short.wav') ? 6 : 33;
      return route.fulfill({json:{ok:true,data:{cost}}});
    }
    if (path.endsWith('/tasks')) submissions.push(path);
    return route.abort();
  });
  await page.goto('/e2e/audio-task-nodes.html?p=fixture&lng=zh');
  const stem = page.locator('.react-flow__node-audioStemNode');
  await expect(stem.getByRole('button',{name:'开始处理',exact:true})).toBeEnabled();
  expect(quotes).toHaveLength(0);
  await page.goto('/e2e/audio-task-nodes.html?p=fixture&lng=zh&ee&wired');
  for (const [type, operation] of [['audioStemNode','separation'],['videoVoiceNode','video'],['videoDubNode','dubbing']]) {
    const separation = operation === 'separation';
    await expect(page.locator('.react-flow__node-'+type).getByRole('button',{
      name:`开始处理 · 预计 ${separation ? 33 : 5} 积分`,
    })).toBeVisible();
    expect(quotes).toContainEqual({operation,model_id:'first',source_url:'/static/projects/fixture/'+(separation?'voice.wav':'scene.mp4')});
  }
  await page.evaluate(async () => {
    const storeModule = '/src/stores/canvasStore.ts';
    const {useCanvasStore} = await import(storeModule);
    useCanvasStore.getState().updateNodeData('audio', {audioUrl:'/static/projects/fixture/short.wav'});
  });
  await expect(stem.getByRole('button',{name:'开始处理 · 预计 6 积分'})).toBeVisible();
  await stem.getByRole('combobox').selectOption('second');
  await expect(stem.getByRole('status')).toHaveText('无法获取积分报价。');
  await expect(stem.getByRole('button',{name:'开始处理',exact:true})).toBeEnabled();
  expect(submissions).toHaveLength(0);
});

for (const [legacy,lang] of [[true,'zh'],[false,'zh'],[true,'en'],[false,'en']] as const) {
  test(`dub subtitles keep their role, format and row (${lang}, legacy=${legacy})`, async ({page}) => {
    const root = '/static/projects/fixture/';
    const results = [
      {type:'audio', url:root+'1.wav'}, {type:'video', url:root+'2.mp4'},
      ...[['subtitles_source','jsonl','6'], ['subtitles','srt','3'],
        ['subtitles_source','srt','5'], ['subtitles','jsonl','4']].map(([label,format,id]) => ({
        type:'subtitle', label, url:root+id+(legacy ? '.'+format+'?v=1' : ''),
        ...(legacy ? {} : {format, language:label==='subtitles' ? 'en' : undefined}),
      })),
    ];
    await page.route('**/api/v1/**', route => {
      const path = new URL(route.request().url()).pathname;
      const data = path.endsWith('/models') ? [{id:'seed',label:'Seed Audio'}] :
        route.request().method()==='POST' ? {task_key:'fixture-job'} :
        [{status:'completed',task_key:'fixture-job',result:{results}}];
      return route.fulfill({json:{ok:true,data}});
    });
    await page.goto(`/e2e/audio-task-nodes.html?p=fixture&lng=${lang}`);
    const dub = page.locator('.react-flow__node-videoDubNode');
    const en = lang === 'en';
    await dub.getByRole('button',{name:en ? 'Run' : '开始处理',exact:true}).click();
    const translated = en ? (legacy ? 'Translated subtitles' : 'Translated subtitles (English)') :
      (legacy ? '译文字幕' : '译文字幕（英语）');
    const source = en ? 'Original subtitles' : '原文字幕';
    for (const [group,format,id] of [
      [translated,'SRT','3'], [translated,'JSONL','4'],
      [source,'SRT','5'], [source,'JSONL','6'],
    ]) {
      const row = dub.getByRole('group',{name:group,exact:true});
      const link = row.getByRole('link',{name:(en ? 'Download ' : '下载 ')+format});
      await expect(link).toHaveAttribute('href', new RegExp('/fixture/'+id+'(?:[.?]|$)'));
      await expect(link).toHaveText(format);
      const labelBox = await row.getByText(group,{exact:true}).boundingBox();
      const linkBox = await link.boundingBox();
      expect(Math.abs((labelBox!.y + labelBox!.height/2) - (linkBox!.y + linkBox!.height/2))).toBeLessThan(2);
    }
    await expect(dub.locator('audio')).toHaveCount(1);
    await expect(dub.locator('video')).toHaveCount(1);
  });
}

test('video script grows from six lines and scrolls for long scripts', async ({page}) => {
  await page.route('**/api/v1/**', route => route.fulfill({json:{ok:true,data:[]}}));
  await page.goto('/e2e/audio-task-nodes.html?p=fixture&lng=zh');
  const node = page.locator('.react-flow__node-videoVoiceNode');
  const field = node.getByRole('textbox', {name:'配音台词与要求'});
  await expect(field).toHaveAttribute('placeholder', /台词：.+\n要求：/);
  await expect(node.getByText(/不会从视频原声提取台词/)).toBeVisible();
  await expect(field).toHaveAttribute('maxlength', '4096');
  await expect(node.getByText('0 / 4096')).toBeVisible();
  const initial = await field.evaluate(el => el.clientHeight);
  expect(initial).toBeGreaterThanOrEqual(await field.evaluate(el => 6 * parseFloat(getComputedStyle(el).lineHeight)));
  const lines = Array(30).fill('话说这旧梁老庄百年门楼').join('\n');
  await field.fill(lines);
  await expect(node.getByText(`${lines.length} / 4096`)).toBeVisible();
  const expanded = await field.evaluate(el => ({height:el.clientHeight, content:el.scrollHeight}));
  expect(expanded.height).toBeGreaterThan(initial);
  expect(expanded.content).toBeGreaterThan(expanded.height);
  await field.fill('');
  await expect.poll(() => field.evaluate(el => el.clientHeight)).toBe(initial);
});

test('Chinese IME commits candidates without saving unfinished pinyin', async ({page}) => {
  const requests: { operation: string; input: string }[] = [];
  await page.route('**/api/v1/**', route => {
    if (route.request().method() === 'POST') {
      requests.push(route.request().postDataJSON());
      return route.fulfill({status:409,json:{detail:'fixture: do not generate'}});
    }
    return route.fulfill({json:{ok:true,data:[{id:'seed',label:'Seed Audio'}]}});
  });
  await page.goto('/e2e/audio-task-nodes.html?p=fixture&lng=zh');
  const session = await page.context().newCDPSession(page);
  for (const [type, operation] of [['videoVoiceNode','video'], ['audioStemNode','separation']]) {
    const node = page.locator(`.react-flow__node-${type}`);
    const field = node.getByRole('textbox');
    const submit = node.getByRole('button',{name:'开始处理',exact:true});
    await field.fill('');
    await field.focus();
    for (const text of ['n','ni','nihao']) {
      await session.send('Input.imeSetComposition', {text, selectionStart:text.length, selectionEnd:text.length});
      await expect(field).toHaveValue(text);
      await expect(submit).toBeDisabled();
    }
    await session.send('Input.insertText',{text:'你好'});
    await expect(field).toHaveValue('你好');
    await session.send('Input.imeSetComposition',{text:'shijie',selectionStart:6,selectionEnd:6});
    await session.send('Input.insertText',{text:'世界'});
    await expect(field).toHaveValue('你好世界');
    await submit.click();
    await expect.poll(() => requests.find(r => r.operation === operation)?.input).toBe('你好世界');
  }
});

test('video score confirms a library override and can restore the wired sample', async ({page}) => {
  const requests: Record<string, unknown>[] = [];
  const voices = [
    {scope:'user_custom', voice_id:'fv_mine', label:'旁白 A', url:'/api/v1/projects/fixture/freezone/audio/voices/fv_mine/media'},
    {scope:'user_custom', voice_id:'id_only', label:'没有文件', exists:false},
  ];
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/references')) return route.fulfill({json:{ok:true,data:{available:[voices[0]], user_voices:voices}}});
    if (path.endsWith('/models')) return route.fulfill({json:{ok:true,data:[{id:'seed',label:'Seed Audio'}]}});
    if (path.endsWith('/tasks') && route.request().method() === 'POST') {
      requests.push(route.request().postDataJSON());
      return route.fulfill({status:409,json:{detail:'fixture: stop after recording request'}});
    }
    return route.abort();
  });
  await page.goto('/e2e/audio-task-nodes.html?p=fixture&lng=zh&wired');
  const node = page.locator('.react-flow__node-videoVoiceNode');
  const submit = node.getByRole('button', {name:'开始处理',exact:true});
  const choose = async () => {
    await node.getByRole('button',{name:'从我的音色选择'}).click();
    await expect(page.getByTitle('没有可用样音，不能用于配音').filter({hasText:'选择'})).toBeDisabled();
    await page.getByRole('button',{name:'选择',exact:true}).filter({visible:true}).first().click();
  };
  await node.getByRole('textbox').fill('欢迎。');
  await choose();
  await expect(submit).toBeDisabled();
  await node.getByRole('button',{name:'取消'}).click();
  await expect(node.getByText(/来自画布/)).toBeVisible();
  await choose();
  await node.getByRole('button',{name:'使用此音色'}).click();
  await expect(node.locator('audio')).toHaveAttribute('src', /fv_mine\/media$/);
  await submit.click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0].account_voice_id).toBe('fv_mine');
  expect(requests[0]).not.toHaveProperty('voice_url');
  await node.getByRole('button',{name:'改用画布音频'}).click();
  await submit.click();
  await expect.poll(() => requests.length).toBe(2);
  expect(requests[1].voice_url).toBe('/static/projects/fixture/voice.wav');
  expect(requests[1]).not.toHaveProperty('account_voice_id');
});

for (const [lang, names] of [
  ['zh', ['视频配音', '视频翻配', '音轨分离']],
  ['en', ['Score video', 'Dub video', 'Audio separation']],
] as const) {
  test(`audio tool labels stay intact when the menu narrows (${lang})`, async ({page}) => {
    await page.goto(`/e2e/audio-task-nodes.html?menu&lng=${lang}`);
    for (const width of [1024, 320]) {
      await page.setViewportSize({width, height: 800});
      const tops = [];
      for (const name of names) {
        const label = page.getByRole('button', {name, exact:true}).locator('span');
        await expect(label).toBeVisible();
        const box = await label.evaluate(el => ({
          height: el.clientHeight, line: parseFloat(getComputedStyle(el).lineHeight),
          fits: el.scrollWidth <= el.clientWidth, top: el.getBoundingClientRect().top,
        }));
        expect(box.height).toBe(box.line);
        expect(box.fits).toBe(true);
        tops.push(box.top);
      }
      expect(tops[0]).toBe(tops[1]);
      if (width === 320) expect(tops[2]).toBeGreaterThan(tops[1]);
      else expect(tops[2]).toBe(tops[1]);
    }
  });
}

test('distinct audio task nodes submit only the selected operation and display every track', async ({ page }, testInfo) => {
  const requests: unknown[] = [];
  let releaseSubmit!: () => void;
  const pendingSubmit = new Promise<void>(resolve => { releaseSubmit = resolve; });
  await page.route('**/api/v1/**', async route => {
    const {pathname} = new URL(route.request().url());
    if (pathname.endsWith('/audio/tasks/models')) {
      return route.fulfill({json:{ok:true,data:[{id:'seed',label:'Seed Audio 1.5'}]}});
    }
    if (pathname.endsWith('/audio/tasks') && route.request().method() === 'POST') {
      requests.push(route.request().postDataJSON());
      await pendingSubmit;
      return route.fulfill({json:{ok:true,data:{task_key:'fixture-job'}}});
    }
    if (pathname.endsWith('/tasks')) return route.fulfill({json:{ok:true,data:[{
      status:'completed', task_key:'fixture-job', result:{results:['人声','伴奏'].map((label,i) =>
        ({label, type:'audio', url:`/static/projects/fixture/${i}.wav`}))}
    }]}});
    return route.abort();
  });
  await page.setViewportSize({width:1190,height:450});
  await page.goto('/e2e/audio-task-nodes.html?p=fixture&lng=zh');
  const submit = '开始处理';
  const voice = page.locator('.react-flow__node-videoVoiceNode');
  const dub = page.locator('.react-flow__node-videoDubNode');
  const stems = page.locator('.react-flow__node-audioStemNode');
  await expect(voice.getByRole('button',{name:submit})).toBeDisabled();
  await voice.getByRole('textbox').fill('欢迎来到今天的节目。');
  await expect(voice.getByRole('button',{name:submit})).toBeEnabled();
  await expect(dub.getByRole('textbox')).toHaveCount(0);
  await expect(dub.getByLabel('目标语言')).toHaveValue('en');
  await expect(stems.getByRole('button',{name:submit})).toBeEnabled();
  await page.screenshot({path:testInfo.outputPath('audio-task-nodes.png')});
  const start = stems.getByRole('button',{name:submit,exact:true});
  await expect(start.locator('svg')).toBeVisible();
  await start.click();
  const working = stems.getByRole('button',{name:'处理中…',exact:true});
  try {
    await expect(working).toBeDisabled();
    await expect(working).toHaveAttribute('aria-busy','true');
    await expect(working.locator('svg')).toBeVisible();
  } finally { releaseSubmit(); }
  await expect(stems.locator('audio')).toHaveCount(2);
  await expect(start).toBeEnabled();
  expect(requests).toEqual([{model_id:'seed',operation:'separation',source_url:'/static/projects/fixture/voice.wav',
    input:'分离人声和背景音乐。'}]);
});
