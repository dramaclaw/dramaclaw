// SPDX-License-Identifier: Elastic-2.0
import { expect, test } from '@playwright/test';

for (const [kind,label,endpoint,retry] of [
  ['gif','动态图','animate',false],
  ['svg','矢量图','vectorize',false],
  ['gif','动态图','animate',true],
] as const) {
  test('image toolbar to '+kind+(retry ? ' with a model change on retry' : ''), async ({page}) => {
    const posts: string[] = [];
    const bodies: unknown[] = [];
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
        data = ['Fast','Pro'].map(tier => ({
          id:'image-'+tier, providerId:'newapi', catalogId:'image-'+tier,
          apiModel:'LingShan-G26-'+tier, label:'G26 '+tier, derivedOutputFormats:[kind],
        }));
      } else if (path.endsWith('generation-credit-cost')) {
        quotes.push(url.search);
        data = {cost:7,display:'7'};
      } else if (route.request().method()==='POST') {
        posts.push(path);
        bodies.push(route.request().postDataJSON());
        if (retry && posts.length === 1) {
          return route.fulfill({status:400,json:{detail:'Test failure'}});
        }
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
    await page.getByRole('button',{name:'G26 Fast',expanded:false}).click();
    await expect(page.getByRole('button',{name:'G26 Fast',pressed:true})).toBeVisible();
    await page.getByRole('button',{name:'G26 Pro',pressed:false}).click();
    await expect(page.getByRole('button',{name:'G26 Pro',expanded:false})).toBeVisible();
    await expect(button).toBeEnabled();
    expect(quotes.some(q => q.includes('image-Pro') && q.includes('LingShan-G26-Pro'))).toBeTruthy();
    await button.click();
    if (retry) {
      await page.getByRole('button',{name:'G26 Pro',expanded:false}).click({timeout:5000});
      await page.getByRole('button',{name:'G26 Fast',pressed:false}).click({timeout:5000});
      await expect(page.getByRole('button',{name:'G26 Fast',expanded:false})).toBeVisible();
      await page.getByRole('button',{name:'重新生成 GIF'}).click({timeout:8000});
      expect(posts).toHaveLength(1);
      await page.getByRole('button',{name:'确认生成'}).click({timeout:5000});
    }
    await expect(page.getByRole('img',{name:label})).toHaveAttribute('src','/static/projects/fixture/test.'+kind,{timeout:12000});
    const download = page.getByRole('button',{name:'下载 '+kind.toUpperCase()});
    await expect(download).toBeVisible();
    const saved = page.waitForEvent('download', {timeout: 8000});
    await download.click();
    expect((await saved).suggestedFilename()).toMatch(new RegExp('\\.' + kind + '$'));
    const tiers = retry ? ['Pro','Fast'] : ['Pro'];
    expect(posts).toEqual(tiers.map(() => '/api/v1/projects/fixture/freezone/image/'+endpoint));
    expect(bodies).toEqual(tiers.map(tier => expect.objectContaining({
      model:'LingShan-G26-'+tier, catalog_id:'image-'+tier,
    })));
  });
}
