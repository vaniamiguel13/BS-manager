/* Customers and the other business modules, against the disposable local browser fixture. */
const {chromium,webkit}=require('playwright');
// Linux WebKit reports the viewport key it does not support (an Android Chrome keyboard hint) as a console error.
const ignoredConsole=/^Viewport argument key "interactive-widget" not recognized and ignored\.$/;
// A refused form comes back with this status, which browsers report too. The steps below check what the page says.
const refusedForm=/the server responded with a status of 400/;
const assert=require('node:assert/strict');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const base=process.env.BS_BROWSER_BASE;
assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(base),'Disposable loopback fixture required');
const artifacts=process.env.BS_BROWSER_ARTIFACTS||fs.mkdtempSync(path.join(os.tmpdir(),'management-business-'));
fs.mkdirSync(artifacts,{recursive:true,mode:0o700});
const pdf={name:'contrato.pdf',mimeType:'application/pdf',buffer:Buffer.from('%PDF-1.4\n%%EOF\n')};
const day=offset=>new Date(Date.now()+offset*86400000).toLocaleDateString('en-CA',{timeZone:'Europe/Lisbon'});

async function open(browser,options,person) {
  const context=await browser.newContext({timezoneId:'Europe/Lisbon',reducedMotion:'reduce',...options});
  const page=await context.newPage();page.setDefaultTimeout(15000);
  const failures=[];
  page.on('pageerror',error=>failures.push(error.message));
  page.on('console',message=>{if(message.type()==='error'&&!ignoredConsole.test(message.text())&&!refusedForm.test(message.text()))failures.push(message.text());});
  page.on('dialog',dialog=>dialog.accept());
  page.on('request',request=>assert(request.url().startsWith(base),'Unexpected external request: '+request.url()));
  await page.goto(base+'/login');
  await page.locator('[name=email]').fill(person+'@example.invalid');
  await page.locator('[name=password]').fill('browser-synthetic-password');
  await Promise.all([page.waitForURL(base+'/'),page.getByRole('button',{name:'Entrar',exact:true}).click()]);
  return {context,page,failures};
}
async function capture(page,name) {
  await page.evaluate(()=>window.scrollTo(0,0));
  await page.screenshot({path:path.join(artifacts,name+'.png'),fullPage:true});
  assert(!(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+2)),name+' overflows the viewport');
}
const save=page=>page.locator('main').getByRole('button',{name:'Guardar',exact:true}).last().click();
const told=(page,text)=>page.locator('.flash').getByText(text,{exact:false}).waitFor();

async function customers(page,name,phone) {
  const label=name+(phone?'-phone':'-desktop'),hospital='Hospital '+label;
  // The menu opens the module: under Comercial on a computer and under Mais on a phone.
  await page.locator(phone?'.nav-more > summary':'.nav-menu:not(.nav-more) > summary').first().click();
  await page.locator('details[open]').getByRole('link',{name:'Organizações',exact:true}).click();
  await page.locator('main').getByRole('link',{name:'+ Nova organização'}).first().click();
  await page.locator('#name').fill(hospital);
  await page.locator('#tax_number').fill('123456780');
  await save(page);
  await page.getByText('Este NIF não é válido',{exact:false}).waitFor();
  assert.equal(await page.locator('#name').inputValue(),hospital);
  assert.equal(await page.evaluate(()=>document.activeElement.id),'tax_number','The first refused field must have the focus');
  await page.locator('#tax_number').fill('');
  await page.locator('#tags').fill('norte, '+label);
  await save(page);
  await page.getByRole('heading',{name:hospital,exact:true}).waitFor();
  const record=page.url().split('#')[0];

  // A conversation and its next step are recorded together, without leaving the page.
  await page.locator('.quick-form > summary').click();
  await page.locator('.quick-form #body').fill('Pediram uma demonstração.');
  await page.locator('.quick-form #next_title').fill('Marcar demonstração '+label);
  await page.locator('.quick-form #next_due').fill(day(0));
  await page.locator('.quick-form .btn-primary').click();
  await told(page,'próximo passo marcado');

  await page.goto(record+'/ficheiros/novo');
  await page.locator('#file').setInputFiles({name:'grande.pdf',mimeType:'application/pdf',buffer:Buffer.alloc(10486000)});
  assert.equal(await page.locator('#file').evaluate(input=>input.validity.customError),true,'A large file must be refused before it is sent');
  await page.locator('#file').setInputFiles(pdf);
  await page.locator('#expires_on').fill(day(10));
  await save(page);
  await told(page,'Ficheiro guardado.');
  const download=await page.request.get(base+await page.getByRole('link',{name:'contrato.pdf',exact:true}).getAttribute('href'));
  assert(download.headers()['content-disposition'].startsWith('attachment'),'Files must be downloads');

  await page.goto(record);
  await page.locator('#oportunidades').getByRole('link',{name:'+ Nova'}).click();
  assert.equal(await page.locator('#lost_reason').isVisible(),false,'The reason belongs only to lost opportunities');
  await page.locator('#title').fill('Venda '+label);
  await page.locator('#value').fill('1.250,50');
  await save(page);
  await told(page,'Oportunidade guardada.');
  await page.goto(base+'/oportunidades/');
  const card=()=>page.locator('.board-card').filter({hasText:'Venda '+label});
  if(phone) {
    await card().locator('.board-move summary').click();
    await card().locator('[name=stage]').selectOption('contactado');
    await card().getByRole('button',{name:'Mudar',exact:true}).click();
  } else await card().dragTo(page.locator('.board-column[data-stage=contactado]'));
  await told(page,'está agora em Contactado');
  assert.equal(await page.locator('.board-column[data-stage=contactado] .board-card').filter({hasText:'Venda '+label}).count(),1);
  await capture(page,label+'-board');
  await card().getByRole('link',{name:'Venda '+label}).click();
  await page.locator('#stage').selectOption('perdido');
  await page.locator('#lost_reason').selectOption('preco');
  await save(page);
  await told(page,'Oportunidade guardada.');
  await page.goto(base+'/oportunidades/relatorio');
  await capture(page,label+'-report');

  await page.goto(base+'/');
  const step=page.locator('.step-list li').filter({hasText:'Marcar demonstração '+label});
  await step.getByRole('button',{name:'Concluir'}).click();
  await told(page,'Próximo passo concluído.');
  assert.equal(await step.count(),0);

  await page.goto(base+'/organizacoes/?q='+encodeURIComponent(label.toUpperCase()));
  await capture(page,label+'-organisations');
  await page.locator('.data-table').getByRole('link',{name:hospital,exact:true}).click();
  await page.locator('.change-history summary').click();
  await capture(page,label+'-organisation');
  await page.locator('.more-actions summary').click();
  await page.getByRole('button',{name:'Arquivar',exact:true}).click();
  await page.getByText('Organização arquivada. Reative-a',{exact:false}).waitFor();
}

async function subscriptions(browser,page,name,phone) {
  const label=name+(phone?'-sub-phone':'-sub-desktop'),clinic='Clínica '+label,plan='Plano '+label;
  await page.goto(base+'/subscricoes/planos/novo');
  await page.locator('#name').fill(plan);
  await save(page);
  await page.getByText('Indique pelo menos um preço.',{exact:false}).waitFor();
  await page.locator('#monthly').fill('100');
  await save(page);
  await told(page,'Plano guardado.');
  await page.goto(base+'/organizacoes/nova');
  await page.locator('#name').fill(clinic);
  await save(page);
  await page.getByRole('heading',{name:clinic,exact:true}).waitFor();
  await page.locator('#subscricoes').getByRole('link',{name:'+ Nova'}).click();
  await page.locator('#plan_id').selectOption({label:plan+' · 100,00\u00a0€ por mês'});
  await page.locator('#quantity').fill('2');
  await page.locator('#discount').fill('7,5');
  await page.locator('#trial_ends_on').fill(day(10));
  await save(page);
  await told(page,'Subscrição guardada.');
  await page.locator('.badge-sub-teste').waitFor();
  const record=page.url().split('#')[0];
  assert((await page.locator('#pagamentos').innerText()).includes('Nada por cobrar'),'A trial must not expect payments');

  await page.locator('.record-header').getByRole('link',{name:'Passar a paga'}).click();
  await page.locator('#effective_on').fill(day(1));
  await page.getByRole('button',{name:'Passar a paga',exact:true}).click();
  await told(page,'A subscrição passou a paga. '+clinic+' passou a cliente.');
  await page.locator('#pagamentos').getByText('185,00\u00a0€').first().waitFor();
  await page.locator('#pagamentos').getByRole('button',{name:'Recebido hoje'}).last().click();
  await told(page,'Pagamento marcado como recebido hoje.');

  await page.locator('.record-header').getByRole('link',{name:'Alterar'}).click();
  await page.locator('#quantity').fill('3');
  await page.locator('#reason').fill('Mais um local.');
  await page.getByRole('button',{name:'Guardar alteração'}).click();
  await told(page,'Alteração guardada.');
  await page.locator('#alteracoes').getByText('Mais um local.').waitFor();
  await capture(page,label+'-changed');
  await page.locator('#alteracoes').getByRole('button',{name:'Desfazer'}).click();
  await told(page,'Última alteração desfeita.');
  assert.equal(await page.locator('#alteracoes').getByText('Mais um local.').count(),0);
  await page.locator('.more-actions summary').click();
  await page.getByRole('link',{name:'Cancelar subscrição',exact:true}).click();
  await page.locator('#reason').fill('Fechou.');
  await page.getByRole('button',{name:'Cancelar subscrição',exact:true}).click();
  await told(page,'Cancelamento marcado.');
  await page.locator('#alteracoes').getByText('Fechou.').waitFor();
  // The list shows what happens next: it becomes paid tomorrow, before the cancellation.
  await page.goto(base+'/subscricoes/');
  await page.locator('.data-table tr').filter({hasText:clinic}).getByText('Passou a paga em',{exact:false}).waitFor();
  await capture(page,label+'-list');
  await page.goto(base+'/subscricoes/receita');
  await capture(page,label+'-revenue');

  // Finance follows the payments, but does not change what was agreed.
  const finance=await open(browser,{viewport:page.viewportSize()},'finance');
  try {
    await finance.page.goto(base+'/subscricoes/pagamentos?estado=paga');
    await finance.page.locator('.data-table tr').filter({hasText:clinic}).getByRole('link',{name:'Editar'}).click();
    await finance.page.locator('#state').selectOption('anulada');
    assert.equal(await finance.page.locator('#paid_on').isVisible(),false,'The date belongs only to a payment received');
    await finance.page.locator('#note').fill('Oferecido');
    await save(finance.page);
    await told(finance.page,'Pagamento guardado.');
    await finance.page.goto(record);
    assert.equal(await finance.page.locator('.record-header .btn').count(),0);
    assert.equal((await finance.page.goto(record+'/alterar')).status(),403);
  } finally {await finance.context.close();}
}

async function withoutScript(browser,name) {
  const {context,page}=await open(browser,{viewport:{width:390,height:844},javaScriptEnabled:false},'seller');
  try {
    await page.goto(base+'/organizacoes/importar');
    const organisation='Clínica importada '+name;
    await page.locator('#file').setInputFiles({name:'lista.csv',mimeType:'text/csv',buffer:Buffer.from('Organização;Contacto\n'+organisation+';Ana\n')});
    await page.getByRole('button',{name:'Ver o que vai ser criado'}).click();
    await page.getByRole('button',{name:'Importar',exact:true}).click();
    await told(page,'Importação concluída: 1 organizações e 1 contactos novos.');
    await page.getByRole('link',{name:organisation,exact:true}).click();
    await page.locator('#contactos').getByText('Ana',{exact:true}).first().waitFor();
    await page.goto(base+'/subscricoes/planos/novo');
    await page.locator('#name').fill('Simples '+name);
    await page.locator('#yearly').fill('1200');
    await save(page);
    await told(page,'Plano guardado.');
    await page.goto(base+'/subscricoes/nova');
    await page.locator('#organisation_id').selectOption({label:organisation});
    await page.locator('#plan_id').selectOption({label:'Simples '+name+' · 1\u00a0200,00\u00a0€ por ano'});
    await page.locator('#interval').selectOption('anual');
    await save(page);
    await told(page,'Subscrição guardada.');
    await page.locator('#pagamentos').getByRole('button',{name:'Recebido hoje'}).click();
    await told(page,'Pagamento marcado como recebido hoje.');
  } finally {await context.close();}
}

async function run(engine,name) {
  const browser=await engine.launch({headless:true});
  try {
    await Promise.all([
      ...[[{width:1440,height:1000},'light'],[{width:390,height:844},'dark']].map(async([viewport,colorScheme])=>{
        const {context,page,failures}=await open(browser,{viewport,colorScheme},'seller');
        await customers(page,name,viewport.width<700);
        assert.deepEqual(failures,[],name+' script errors');
        await context.close();
      }),
      ...[[{width:1440,height:1000},'dark'],[{width:390,height:844},'light']].map(async([viewport,colorScheme])=>{
        const {context,page,failures}=await open(browser,{viewport,colorScheme},'seller');
        await subscriptions(browser,page,name,viewport.width<700);
        assert.deepEqual(failures,[],name+' script errors');
        await context.close();
      }),
      withoutScript(browser,name),
      (async()=>{
        const {context,page}=await open(browser,{viewport:{width:1440,height:1000}},'worker');
        assert.equal(await page.getByRole('link',{name:'Organizações'}).count(),0,'Customers are only for people given that area');
        assert.equal((await page.goto(base+'/organizacoes/')).status(),403);
        await context.close();
      })(),
    ]);
  } finally {await browser.close();}
}
(async()=>{
  await Promise.all([run(chromium,'chromium'),run(webkit,'webkit')]);
  console.log('PASS: customers from first contact to a closed opportunity, files, subscriptions from trial to cancellation, payments, import without JavaScript and access, in Chromium/WebKit on desktop and phone.');
  console.log('Screenshots: '+artifacts);
})().catch(error=>{console.error(error);process.exitCode=1;});
