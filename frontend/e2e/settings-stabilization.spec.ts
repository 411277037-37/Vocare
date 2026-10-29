import AxeBuilder from "@axe-core/playwright";
import { test, expect, login, bind, value } from "./fixtures";

test("settings stabilization: inline settings device access and independent safety recording", async ({ world }) => {
  const senior = await world.account();
  const families = [await world.account("family"), await world.account("family"), await world.account("family")];
  for (const family of families) await bind(senior, family, false);
  const page = senior.page;
  await login(page, senior);
  await page.getByRole("button", {name:"更多功能", exact:true}).click();
  await page.getByRole("button", {name:"機器人與裝置", exact:true}).click();
  await expect(page.locator('.sidebar nav .active')).toHaveAttribute('aria-label','機器人與裝置');
  const deviceCenter = page.locator('[aria-label="裝置管理中心"]');
  await expect(deviceCenter).toBeVisible();
  await expect(deviceCenter.getByRole('heading', {name:'機器人目前狀態', exact:true})).toBeVisible();
  await expect(deviceCenter.locator('.device-report-source').getByText('Android 手機', {exact:true})).toBeVisible();
  await page.getByRole('button',{name:'設定與隱私',exact:true}).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.locator('.settings-summary-card')).toHaveCount(3);
  await expect(page.locator('.settings-page-panel')).toHaveCount(3);
  await expect(page.getByRole('tab', {name:'個人與介面'})).toHaveAttribute('aria-selected','true');
  await page.getByRole('button',{name:'管理家人權限',exact:true}).click();
  await expect(page.getByRole('tab', {name:'家人與分享'})).toHaveAttribute('aria-selected','true');
  const familyChoices = page.locator('.family-settings-list > button');
  const detail = page.locator('.family-settings-person');
  await expect(familyChoices).toHaveCount(3);
  await expect(detail).toHaveCount(1);
  await detail.getByLabel('緊急聯絡順位').selectOption('1');
  await expect(detail.getByRole('status')).toHaveText('分享設定已儲存');
  await familyChoices.nth(1).click();
  await detail.getByLabel('緊急聯絡順位').selectOption('2');
  await expect(detail.getByRole('status')).toHaveText('分享設定已儲存');
  await familyChoices.nth(2).click();
  await detail.getByLabel('緊急聯絡順位').selectOption('1');
  await expect(detail.getByRole('status')).toHaveText('分享設定已儲存');
  await familyChoices.nth(0).click();
  await expect(detail.getByLabel('緊急聯絡順位')).toHaveValue('');
  for (const [width, scale] of [[1440,1],[390,2]]) {
    await page.setViewportSize({width,height:1000});
    await page.evaluate(size=>{document.documentElement.style.fontSize=`${size*100}%`;},scale);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    const violations=(await new AxeBuilder({page}).include('.settings-overview-page').analyze()).violations.filter(v=>['critical','serious'].includes(v.impact??''));
    expect(violations.map(v=>v.id)).toEqual([]);
  }
  await page.setViewportSize({width:1440,height:1000});
  await page.evaluate(()=>{document.documentElement.style.fontSize='100%';});
  await page.getByRole('button',{name:'邀請家人',exact:true}).click();
  await expect(page.locator('.account-menu')).toHaveAttribute('open','');
  await page.locator('.account-menu > summary').click();
  await page.getByRole('button',{name:'安全與求助',exact:true}).click();
  await page.getByRole('button',{name:'我需要幫助',exact:true}).click();
  await page.getByRole('button',{name:/請家人來幫我/}).click();
  const dialog=page.getByRole('dialog',{name:'求助確認'});
  await expect(dialog.getByRole('combobox')).toHaveValue(String(families[2].id));
  await dialog.getByRole('button',{name:'確認通知家人',exact:true}).click();
  await expect(dialog.getByRole('status')).toContainText('求助已記錄，但目前無法傳送訊息');
  const records=await value<{help_type:string}[]>(`seniors/${senior.id}/check-ins`,senior.token);
  expect(records.filter(r=>r.help_type==='family_assistance')).toHaveLength(1);
  for(const family of families){
    await value(`family-links/${senior.id}/${family.id}`,senior.token,{can_use_messages:true},'PATCH');
    expect(await value(`messages?senior_id=${senior.id}&family_member_id=${family.id}`,senior.token)).toEqual([]);
  }
});
