import {createRequire} from 'node:module';
const require=createRequire(process.env.VOCARE_ACCEPT_FRONTEND + '/package.json');
const {chromium}=require('@playwright/test');
const browser=await chromium.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true});
try {
  const page=await browser.newPage({baseURL:process.env.VOCARE_ACCEPT_ORIGIN,viewport:{width:1280,height:900}});
  await page.goto('/');
  await page.getByLabel('Email',{exact:true}).fill(process.env.VOCARE_TEST_EMAIL);
  await page.getByLabel('密碼',{exact:true}).fill(process.env.VOCARE_TEST_PASSWORD);
  const logged=page.waitForResponse(response=>response.url().endsWith('/auth/me') && response.status()===200);
  await page.getByRole('button',{name:'登入',exact:true}).click();
  await logged;
  await page.getByRole('button',{name:'更多功能',exact:true}).click();
  await page.getByRole('button',{name:'設定與隱私',exact:true}).click();
  await page.getByRole('button',{name:'查看個人記憶',exact:true}).click();
  const dialog=page.getByRole('dialog').filter({hasText:'記憶紀錄'});
  await dialog.getByText(/喜歡喝豆漿|愛喝豆漿/).first().waitFor({state:'visible'});
  await dialog.getByRole('button',{name:'刪除',exact:true}).first().click();
  const confirm=page.getByRole('alertdialog');
  await confirm.getByLabel('刪除後暫停保存').uncheck();
  await confirm.getByLabel('不再記住這件事').check();
  const saved=page.waitForResponse(response=>response.request().method()==='PATCH' && response.url().includes('/assistant/memories') && response.status()===200);
  await confirm.getByRole('button',{name:'確定刪除',exact:true}).click();
  const result=await (await saved).json();
  if(result.block_applied!==true || result.pause_applied!==false)throw Error('Unconfirmed memory action');
  await dialog.getByText(/已禁止再次保存這項偏好/).waitFor({state:'visible'});
  await dialog.getByText('禁止再次保存（1）',{exact:true}).waitFor({state:'visible'});
  process.stdout.write(JSON.stringify({browser_login:true,memory_center:true,delete_and_block:true,saving_enabled:true}));
} finally { await browser.close(); }
