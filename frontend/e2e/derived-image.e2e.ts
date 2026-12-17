// SPDX-License-Identifier: Elastic-2.0
import { expect, test } from '@playwright/test';

for (const [kind,label,endpoint] of [['gif','动态图','animate'],['svg','矢量图','vectorize']]) {
  test('image toolbar to '+kind, async ({page}) => {
    const posts: string[] = [];
    const quotes: string[] = [];
    // This fixture has no saved project. Keep Vite dependency refreshes from resetting its in-memory store.
    await page.routeWebSocket(/127\.0\.0\.1:5199\//, () => {});
    await page.route('**/static/projects/fixture/*', route => route.request().url().endsWith('.gif') ? route.fulfill({
      contentType: 'image/gif',
      body: Buffer.from('R0lGODlhCAAIAIEAAP+lAAAAAAAAAAAAACH/C05FVFNDQVBFMi4wAwEAAAAh+QQAFAAAACwAAAAACAAIAAAIDwABCBxIsKDBgwgTKkwYEAAh+QQBFAABACwAAAAACAAIAIEAAP8AAAAAAAAAAAAIDwABCBxIsKDBgwgTKkwYEAA7', 'base64'),
    }) : route.fulfill({
      contentType:'image/svg+xml',
      body:'<svg xmlns="http://www.w3.org/2000/svg" width="180" height="320"><circle cx="90" cy="140" r="45" fill="orange"/></svg>',
    }));
    await page.route('**/api/v1/**', route => {
      const url = new URL(route.request().url());
      const path = url.pathname;
      let data: unknown = [];
      if (path.endsWith('/image/models')) {
        data = [{id:'image-26', providerId:'newapi', catalogId:'image-26', apiModel:'LingShan-G26-Fast', label:'G26', derivedOutputFormats:[kind]}];
      } else if (path.endsWith('generation-credit-cost')) {
        quotes.push(url.search);
        data = {cost:7,display:'7'};
      } else if (route.request().method()==='POST') {
        posts.push(path);
        data = {task_type:'freezone_gen',task_key:'j',job_id:'j'};
      } else if (path.endsWith('/tasks')) {
        data = [{task_type:'freezone_gen',task_key:'j',status:'completed',result:{output_url:'/static/projects/fixture/test.'+kind}}];
      }
      return route.fulfill({json:{ok:true,data}});
    });
    await page.goto('/e2e/derived-image.html?p=fixture&canvas=c&lng=zh');
    await page.getByRole('button',{name:label,exact:true}).click({timeout:25000});
    const button=page.getByRole('button',{name:'生成',exact:true});
    await expect(button).toBeEnabled({timeout:8000});
    expect(quotes.some(q => q.includes('freezone.image_generate') && q.includes('LingShan-G26-Fast'))).toBeTruthy();
    await button.click();
    await expect(page.getByRole('img',{name:label})).toHaveAttribute('src','/static/projects/fixture/test.'+kind,{timeout:12000});
    const download = page.getByRole('button',{name:'下载 '+kind.toUpperCase()});
    await expect(download).toBeVisible();
    const saved = page.waitForEvent('download', {timeout: 8000});
    await download.click();
    expect((await saved).suggestedFilename()).toMatch(new RegExp('\\.' + kind + '$'));
    expect(posts).toEqual(['/api/v1/projects/fixture/freezone/image/'+endpoint]);
  });
}
