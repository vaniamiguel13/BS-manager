/* Customers and the other business modules, against the disposable local browser fixture. */
const {chromium,webkit}=require('playwright');
// Linux WebKit reports the viewport key it does not support (an Android Chrome keyboard hint) as a console error.
const ignoredConsole=/^Viewport argument key "interactive-widget" not recognized and ignored\.$/;
// A refused form comes back with this status, which browsers report too. The steps below check what the page says.
const refusedForm=/the server responded with a status of (400|409)/;
const assert=require('node:assert/strict');
const crypto=require('node:crypto');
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
  // The menu opens the module.
  await page.locator('.nav-more > summary').click();
  await page.locator('details[open]').getByRole('link',{name:'Organizações',exact:true}).click();
  await page.locator('main').getByRole('link',{name:'+ Nova organização'}).first().click();
  await page.locator('#name').fill(hospital);
  await page.locator('#tax_number').fill('123456780');
  await save(page);
  await page.getByText('Este NIF não é válido',{exact:false}).waitFor();
  assert.equal(await page.locator('#name').inputValue(),hospital);
  await page.waitForFunction(()=>document.activeElement.id==='tax_number'); // The first refused field gets the focus.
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
  await page.locator('#lost_reason').waitFor({state:'hidden'}); // The reason belongs only to lost opportunities.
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
  } else await card().dragTo(page.locator('.board-column[data-value=contactado]'));
  await told(page,'está agora em Contactado');
  assert.equal(await page.locator('.board-column[data-value=contactado] .board-card').filter({hasText:'Venda '+label}).count(),1);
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
    await finance.page.locator('#paid_on').waitFor({state:'hidden'}); // The date belongs only to a payment received.
    await finance.page.locator('#note').fill('Oferecido');
    await save(finance.page);
    await told(finance.page,'Pagamento guardado.');
    await finance.page.goto(record);
    assert.equal(await finance.page.locator('.record-header .btn').count(),0);
    assert.equal((await finance.page.goto(record+'/alterar')).status(),403);
  } finally {await finance.context.close();}
}

async function finance(browser,page,name,phone) {
  const label=name+(phone?'-fin-phone':'-fin-desktop'),clinic='Centro '+label,number='FT '+label,viewport={viewport:page.viewportSize()};
  const seller=await open(browser,viewport,'seller');
  try {
    await seller.page.goto(base+'/organizacoes/nova');
    await seller.page.locator('#name').fill(clinic);
    await save(seller.page);
    await seller.page.getByRole('heading',{name:clinic,exact:true}).waitFor();
  } finally {await seller.context.close();}

  // Somebody without any area asks to be repaid, and Finance decides.
  const worker=await open(browser,viewport,'worker');
  try {
    await worker.page.locator('.nav-more > summary').click();
    await worker.page.locator('details[open]').getByRole('link',{name:'As minhas despesas',exact:true}).click();
    await worker.page.locator('main').getByRole('link',{name:'+ Pedir reembolso'}).click();
    await worker.page.locator('#description').fill('Comboio '+label);
    await worker.page.locator('#vat').waitFor({state:'hidden'}); // Only another rate needs its own amount.
    await worker.page.locator('#total').fill('24,60');
    await worker.page.locator('#category').selectOption('deslocacoes');
    await worker.page.locator('#file').setInputFiles({...pdf,name:'recibo.pdf'});
    await worker.page.getByRole('button',{name:'Enviar para aprovação'}).click();
    await told(worker.page,'Despesa guardada.');
    await worker.page.locator('.fact-list').getByText('4,60\u00a0€ (23%)').waitFor();
    await page.goto(base+'/despesas/empresa');
    const request=page.locator('.review-item').filter({hasText:'Comboio '+label});
    await request.getByRole('button',{name:'Aprovar'}).click();
    await told(page,'Despesa aprovada.');
    await page.goto(worker.page.url());
    await page.getByRole('button',{name:'Marcar como paga'}).click();
    await told(page,'Despesa marcada como paga.');
    await worker.page.goto(base+'/despesas/');
    await worker.page.locator('.data-table tr').filter({hasText:'Comboio '+label}).getByText('Paga',{exact:true}).waitFor();
    await capture(worker.page,label+'-mine');
    assert.equal((await worker.page.goto(base+'/despesas/empresa')).status(),403);
  } finally {await worker.context.close();}

  await page.goto(base+'/despesas/empresa/nova');
  await page.locator('#description').fill('Licença '+label);
  await page.locator('#total').fill('50');
  await page.locator('#vat_rate').selectOption('outra');
  await page.locator('#vat').fill('60');
  await page.locator('#category').selectOption('software');
  await save(page);
  await page.getByText('O IVA não pode ser maior do que o total.').waitFor();
  await page.locator('#vat').fill('6');
  await save(page);
  await told(page,'Despesa guardada.');

  await page.goto(base+'/faturas/nova');
  await page.locator('#number').fill(number);
  await page.locator('#organisation_id').selectOption({label:clinic});
  await page.locator('#net').fill('1.000');
  await save(page);
  await told(page,'Fatura guardada.');
  const invoice=page.url().split('#')[0];
  await page.locator('#amount').fill('230');
  await save(page);
  await told(page,'Pagamento registado.');
  await page.locator('.badge-invoice-parcial').waitFor();
  await capture(page,label+'-invoice');

  // The bank received the rest. The suggestion with this invoice number comes first.
  await page.goto(base+'/financas/banco/importar');
  const previewStatement=async csv=>{
    await page.locator('#file').setInputFiles({name:'extrato.csv',mimeType:'text/csv',buffer:Buffer.from(csv)});
    await page.getByRole('button',{name:'Ver os movimentos'}).click();
  };
  await previewStatement('Data;Descrição;Montante\n'+day(0)+';COMISSAO '+label+';+-1,50\n');
  await page.getByText('Há valores que não se conseguem ler nas linhas 2.').first().waitFor();
  await previewStatement('Data,Descrição,Débito,Crédito\n'+day(0)+',COMISSAO '+label+',1,50\n');
  await page.getByText('Indique apenas um débito ou um crédito nas linhas 2.').first().waitFor();
  await previewStatement('Data;Descrição;Montante;Saldo\n'+day(0)+';TRF '+number+';1.000,00;5.000,00\n'+day(0)+';COMISSAO '+label+';-1,50;4.998,50\n');
  await page.getByRole('button',{name:'Importar',exact:true}).click();
  await told(page,'2 movimentos importados.');
  const movement=text=>page.locator('.bank-list > li').filter({hasText:text});
  await capture(page,label+'-bank');
  await movement('TRF '+number).getByRole('button',{name:'É este'}).click();
  await told(page,'Movimento conferido.');
  await movement('COMISSAO '+label).locator('summary').click();
  await movement('COMISSAO '+label).locator('[name=reason]').fill('Comissão do banco');
  await movement('COMISSAO '+label).getByRole('button',{name:'Guardar'}).click();
  await told(page,'Movimento marcado como sem registo.');
  await page.goto(invoice);
  await page.locator('.badge-invoice-paga').waitFor();
  await page.goto(base+'/financas/');
  await capture(page,label+'-month');
  const pack=await page.request.get(base+await page.getByRole('link',{name:'Ficheiro para o contabilista'}).getAttribute('href'));
  assert(pack.headers()['content-type'].startsWith('application/zip')&&(await pack.body()).subarray(0,2).toString()==='PK','The accountant file must be a ZIP');
}

async function projects(browser,page,name,phone) {
  const label=name+(phone?'-phone':'-desktop'),member='member-'+label,project='Projeto '+label,task='Rever '+label;
  await page.locator('.nav-more > summary').click();
  await page.locator('details[open]').getByRole('link',{name:'Projetos',exact:true}).click();
  await page.locator('main').getByRole('link',{name:'+ Novo projeto'}).first().click();
  await page.locator('#name').fill(project);
  await page.locator('#ends_on').fill(day(-3));
  await page.getByRole('checkbox',{name:'Synthetic '+member,exact:true}).check();
  await save(page);
  await page.getByText('O fim não pode ser anterior ao início.').waitFor();
  assert(await page.getByRole('checkbox',{name:'Synthetic '+member,exact:true}).isChecked(),'A refused form must keep the people chosen');
  await page.locator('#ends_on').fill(day(40));
  await page.locator('#budget_hours').fill('10');
  await save(page);
  await told(page,'Projeto guardado.');
  const record=page.url().split('#')[0];
  await page.locator('#marcos').getByRole('link',{name:'+ Novo'}).click();
  await page.locator('#title').fill('Entrega '+label);
  await page.locator('#due_on').fill(day(30));
  await save(page);
  await page.goto(record);
  await page.locator('.record-header').getByRole('link',{name:'+ Nova tarefa'}).click();
  await page.locator('#title').fill(task);
  await page.locator('#assignee_id').selectOption({label:'Synthetic '+member});
  await page.locator('#due_on').fill(day(0));
  await page.locator('#estimate').fill('1:30');
  await page.locator('#repeats').selectOption('semanal');
  await save(page);
  await told(page,'Tarefa guardada.');
  const card=()=>page.locator('.board-card').filter({hasText:task});
  if(phone) {
    await card().locator('.board-move summary').click();
    await card().locator('[name=status]').selectOption('emcurso');
    await card().getByRole('button',{name:'Mudar',exact:true}).click();
  } else await card().dragTo(page.locator('.board-column[data-value=emcurso]'));
  await told(page,'está agora em Em curso');
  await capture(page,label+'-project');
  await card().getByRole('link',{name:task,exact:true}).click();
  await page.locator('#new-item').fill('Primeiro ponto\nSegundo ponto');
  await page.locator('#pontos').getByRole('button',{name:'Adicionar'}).click();
  await page.locator('#pontos').getByRole('button',{name:'Primeiro ponto',exact:true}).click();
  await page.locator('#pontos .count-pill').getByText('1/2').waitFor();
  await page.locator('#comment-body').fill('Consegues ver?');
  await page.locator('.mention-row').getByRole('button',{name:'@Synthetic '+member,exact:true}).click();
  await page.getByRole('button',{name:'Comentar',exact:true}).click();
  await told(page,'Avisámos Synthetic '+member);
  await capture(page,label+'-task');

  // The other person finds it on the home page, counts time and fills in the week.
  const other=await open(browser,{viewport:page.viewportSize()},member);
  try {
    await other.page.locator('.card').filter({hasText:'Comentários para si'}).getByRole('link',{name:task}).click();
    await other.page.getByRole('button',{name:'Contar tempo'}).click();
    await told(other.page,'Confirme as horas.');
    await other.page.locator('.timer-strip').getByRole('link',{name:task,exact:true}).waitFor();
    assert.equal(await other.page.locator('[name=title]').inputValue(),'Trabalho anterior');
    await other.page.locator('[name=hours]').fill('2');
    await capture(other.page,label+'-timer-review');
    await other.page.getByRole('button',{name:'Guardar',exact:true}).click();
    await told(other.page,'Registo guardado.');
    await other.page.getByRole('heading',{name:task,exact:true}).waitFor();
    await other.page.goto(base+'/calendario/');
    await other.page.locator('.timer-strip').getByRole('button',{name:'Parar'}).click();
    await told(other.page,'Passou menos de um minuto');
    assert.equal(await other.page.locator('.timer-strip').count(),0);
    await other.page.goto(base+'/tarefas/semana');
    const line=other.page.locator('.week-grid tbody tr').filter({hasText:task});
    await line.locator('.week-cell input:not([type=hidden])').first().fill('9:75');
    await other.page.getByRole('button',{name:'Guardar semana'}).click();
    await other.page.getByText('Use 1:30 ou 1,5, até 24.').waitFor();
    await line.locator('.week-cell input:not([type=hidden])').first().fill('1,75');
    assert.equal(await line.locator('[data-total]').innerText(),'1h45','The total must follow what is typed');
    await capture(other.page,label+'-week');
    await other.page.getByRole('button',{name:'Guardar semana'}).click();
    await told(other.page,'Semana guardada.');
    await other.page.goto(base+'/a-fazer/');
    await other.page.locator('.step-list li, .task-list li').filter({hasText:task}).getByRole('button',{name:'Concluir'}).click();
    await told(other.page,'A próxima ficou para');
    assert.equal((await other.page.goto(record+'/editar')).status(),403,'Only the lead changes the plan');
    assert.equal((await other.page.goto(base+'/projetos/resultados')).status(),403);
    assert.deepEqual(other.failures.filter(text=>!text.includes('403')),[],name+' script errors');
  } finally {await other.context.close();}
  await page.goto(record);
  await page.locator('.fact-list').getByText('1h45 de 10h00').waitFor();
  assert.equal(await page.locator('.board-column[data-value=feito] .board-card').filter({hasText:task}).count(),1);
  assert.equal(await page.locator('.board-column[data-value=porfazer] .board-card').filter({hasText:task}).count(),1);
  await page.goto(base+'/projetos/?vista=cronograma');
  await page.locator('main').getByRole('link',{name:project,exact:true}).first().waitFor();
  await capture(page,label+'-timeline');
  await page.goto(base+'/projetos/carga');
  await capture(page,label+'-workload');
}

async function staff(browser,page,name,phone) {
  const label=name+(phone?'-phone':'-desktop'),hire='hire-'+label,person='Synthetic '+hire,laptop='Portátil '+label,policy='Política '+label;
  await page.locator('.nav-more > summary').click();
  await page.locator('details[open]').getByRole('link',{name:'Equipa',exact:true}).click();
  await page.locator('main [name=q]').fill(hire);
  await page.getByRole('button',{name:'Filtrar'}).click();
  await page.locator('main').getByRole('link',{name:person,exact:true}).click();
  await page.waitForURL(/\/equipa\/\d+$/);
  const record=page.url();
  await page.getByRole('link',{name:'Editar ficha'}).click();
  await page.locator('#job_title').fill('Engenharia '+label);
  await page.locator('#manager_id').selectOption({label:'Synthetic worker'});
  await page.locator('#contract').selectOption('semtermo');
  await page.locator('#starts_on').fill(day(-10));
  await page.locator('#contract_ends_on').fill(day(40));
  await save(page);
  await page.getByText('Um contrato sem termo não tem data de fim.').waitFor();
  await page.locator('#contract').selectOption('certo');
  await save(page);
  await told(page,'Ficha guardada.');
  await page.locator('.more-actions summary').click();
  await page.getByRole('link',{name:'Preparar a entrada',exact:true}).click();
  await page.locator('#steps').fill('Assinar o contrato\nEntregar o equipamento');
  await page.getByRole('button',{name:'Criar lista'}).click();
  await told(page,'Lista criada.');
  await page.locator('#listas').getByRole('button',{name:'Assinar o contrato'}).click();
  await page.locator('#listas .count-pill').getByText('1/2').waitFor();
  await page.goto(base+'/equipamento/novo');
  await page.locator('#name').fill(laptop);
  await page.locator('#serial').fill('SN-'+label);
  await save(page);
  await page.locator('#user_id').selectOption({label:person});
  await page.getByRole('button',{name:'Entregar',exact:true}).click();
  await told(page,'Entregue a '+person);
  const equipment=page.url();
  await capture(page,label+'-equipment');
  await page.goto(base+'/documentos/novo');
  await page.locator('#title').fill(policy);
  await page.locator('#body').fill('Peça as férias com antecedência.');
  await page.locator('#file').setInputFiles(pdf);
  await save(page);
  await told(page,'Documento guardado.');
  const document=page.url();
  await page.goto(base+'/equipa/avisos/novo');
  await page.locator('#title').fill('Aviso '+label);
  await save(page);
  await told(page,'Aviso guardado.');
  await page.goto(base+'/equipa/prazos');
  await page.locator('.card').filter({hasText:'A tratar'}).getByText(person).first().waitFor();
  await capture(page,label+'-dates');

  // The new colleague reads, confirms and writes their own details.
  const viewport=page.viewportSize(),monday=(8-new Date().getDay())%7+14,other=await open(browser,{viewport},hire);
  try {
    await other.page.locator('.notice-board').getByText('Aviso').first().waitFor();
    await other.page.locator('main').getByRole('link',{name:policy}).click();
    await other.page.getByRole('button',{name:'Li e compreendi'}).click();
    await told(other.page,'Leitura confirmada.');
    await other.page.goto(record);
    await other.page.locator('#equipamento').getByText(laptop).waitFor();
    assert.equal(await other.page.getByRole('link',{name:'Editar ficha'}).count(),0);
    await other.page.getByRole('link',{name:'Os meus dados'}).click();
    await other.page.locator('#emergency_name').fill('Pessoa próxima');
    await other.page.locator('#birth_day').fill('31');
    await save(other.page);
    await other.page.getByText('Indique o telefone deste contacto.').waitFor();
    await other.page.locator('#emergency_phone').fill('910 000 000');
    await other.page.locator('#birth_day').fill('');
    await save(other.page);
    await told(other.page,'Os seus dados foram guardados.');
    await other.page.locator('#emergencia').getByText('Pessoa próxima').waitFor();
    await capture(other.page,label+'-record');
    assert.equal((await other.page.goto(base+'/equipa/prazos')).status(),403);
    for(const [kind,offset] of [['ferias',monday],['baixa',monday+7]]) {
      await other.page.goto(base+'/ferias/');
      await other.page.locator('#leave-request [name=kind]').selectOption(kind);
      await other.page.locator('#leave-request [name=start_date]').fill(day(offset));
      await other.page.locator('#leave-request [name=end_date]').fill(day(offset+4));
      await other.page.locator('#leave-request [name=reason]').fill('Motivo '+kind+' '+label);
      await other.page.getByRole('button',{name:'Submeter pedido'}).click();
      await told(other.page,'Aguarda aprovação.');
    }
    assert.deepEqual(other.failures.filter(text=>!text.includes('403')),[],name+' script errors');
  } finally {await other.context.close();}

  // The person they answer to decides the holiday, and of the medical leave only learns the dates.
  const lead=await open(browser,{viewport},'worker');
  try {
    await lead.page.goto(base+'/ferias/');
    const requests=lead.page.locator('.review-item').filter({hasText:person});
    await requests.filter({hasText:'Indisponível'}).getByText('Só um administrador vê os detalhes').waitFor();
    assert.equal(await lead.page.getByText('Motivo baixa '+label).count(),0,'A team lead must not read medical details');
    await capture(lead.page,label+'-lead');
    await requests.filter({hasText:'Motivo ferias '+label}).getByRole('button',{name:'Aprovar'}).click();
    await told(lead.page,'Decisão guardada com histórico.');
    assert.equal((await lead.page.goto(equipment)).status(),403);
  } finally {await lead.context.close();}
  await page.goto(document);
  await page.locator('.entry-row').filter({hasText:person}).getByText(new Date().toLocaleDateString('pt-PT',{timeZone:'Europe/Lisbon'})).waitFor();
  await capture(page,label+'-document');
  await page.goto(equipment);
  await page.locator('#note').fill('Em bom estado');
  await page.getByRole('button',{name:'Receber',exact:true}).click();
  await told(page,'Equipamento recebido.');
}

async function time(browser,page,name,phone) {
  const label=name+(phone?'-phone':'-desktop'),me='time-'+label,person='Synthetic '+me,meeting='Reunião '+label,viewport=page.viewportSize();
  // Working days: two for leave, then one for the company holiday of each run.
  const [holiday,sick,...bridges]=process.env.BS_BROWSER_WORKDAYS.split(','),bridge=bridges[['chromium-desktop','chromium-phone','webkit-desktop','webkit-phone'].indexOf(label)];
  const [thisYear,thisMonth]=day(0).split('-').map(Number),month=new Date(Date.UTC(thisYear,thisMonth-2,1)).toISOString().slice(0,7);
  await page.goto(base+'/picagens/nova');
  await page.locator('[name=user_id]').selectOption({label:person});
  await page.locator('[name=start]').fill(month+'-05T09:00');
  await page.locator('[name=end]').fill(month+'-05T17:30');
  await page.locator('[name=reason]').fill('Registo em falta');
  await save(page);
  await told(page,'Picagem guardada com histórico.');
  await page.goto(base+'/ferias/feriados/novo');
  await page.locator('#name').fill('Ponte '+label);
  await page.locator('#day').fill(bridge);
  await page.locator('#yearly').uncheck();
  await save(page);
  await told(page,'Feriado guardado.');
  await page.locator('.entry-row').filter({hasText:'Ponte '+label}).getByText('Da empresa, só este ano').waitFor();
  await capture(page,label+'-holidays');

  // A weekly meeting with one guest.
  await page.goto(base+'/calendario/evento/novo');
  await page.locator('[name=title]').fill(meeting);
  await page.locator('[name=start]').fill(day(1)+'T10:00');
  await page.locator('[name=end]').fill(day(1)+'T11:00');
  await page.locator('[name=repeats]').selectOption('semanal');
  await page.locator('.guest-list summary').click();
  await page.locator('.guest-list').getByLabel(person,{exact:true}).check();
  await page.getByRole('button',{name:'Criar',exact:true}).click();
  await told(page,'Evento criado.');
  const event=page.url().split('?')[0];
  await page.getByRole('button',{name:'Cancelar só este dia'}).nth(1).click();
  await told(page,'Este dia foi cancelado.');
  await page.getByRole('button',{name:'Repor'}).waitFor();

  // The colleague replies, takes a break, marks an office day, asks for half a day and confirms last month.
  const other=await open(browser,{viewport},me);
  try {
    const invitation=other.page.locator('.waiting-card .entry-row').filter({hasText:meeting});
    await invitation.getByText('A resposta aplica-se a toda a série.').waitFor();
    await capture(other.page,label+'-invitation');
    await invitation.getByRole('button',{name:'Talvez'}).click();
    await told(other.page,'Resposta guardada.');
    assert.equal(other.page.url(),base+'/');
    const selected=event+'?dia='+day(15);
    await other.page.goto(selected);
    await other.page.getByText('A resposta aplica-se a toda a série.').waitFor();
    await capture(other.page,label+'-reply');
    await other.page.locator('.reply-form [value=sim]').click();
    await told(other.page,'Resposta guardada.');
    assert.equal(other.page.url(),selected);
    assert.equal(await other.page.locator('.back-link').getAttribute('href'),'/calendario/?data='+day(15));
    await other.page.goto(base+'/');
    await other.page.getByRole('button',{name:'Registar entrada'}).click();
    await other.page.getByRole('button',{name:'Fazer pausa'}).click();
    await other.page.locator('.clock').getByText('Em pausa desde as').waitFor();
    await capture(other.page,label+'-break');
    await other.page.getByRole('button',{name:'Voltar ao trabalho'}).click();
    await other.page.getByRole('button',{name:'Registar saída'}).click();
    await told(other.page,'Saída registada.');
    await other.page.goto(base+'/escritorio/?semana='+day(7));
    const first=other.page.locator('.office-week > li').first();
    await first.getByRole('button',{name:'Vou',exact:false}).click();
    await told(other.page,'Marcado: vai ao escritório.');
    await first.getByText(person).waitFor();
    await capture(other.page,label+'-office');
    for(const [kind,on] of [['ferias',holiday],['baixa',sick]]) {
      await other.page.goto(base+'/ferias/');
      await other.page.locator('#leave-request [name=kind]').selectOption(kind);
      await other.page.locator('#leave-request [name=start_date]').fill(on);
      await other.page.locator('#leave-request [name=half]').selectOption(kind==='ferias'?'manha':'');
      if(kind==='ferias') await other.page.locator('#estimate-days').getByText('0,5').waitFor();
      await other.page.getByRole('button',{name:'Submeter pedido'}).click();
      await told(other.page,'Aguarda aprovação.');
    }
    await other.page.getByRole('link',{name:'Histórico e comprovativos'}).first().click();
    await other.page.locator('#file').setInputFiles({...pdf,name:'atestado.pdf'});
    await other.page.getByRole('button',{name:'Juntar comprovativo'}).click();
    await told(other.page,'Comprovativo guardado.');
    await other.page.goto(base+'/');
    await other.page.locator('.waiting-card').getByRole('link',{name:'Ver folha'}).click();
    await other.page.getByRole('button',{name:'Confirmar o mês'}).click();
    await told(other.page,'Mês confirmado.');
    await other.page.goto(base+'/ferias/mapa');
    await other.page.locator('.leave-map').getByText(person,{exact:true}).waitFor();
    await capture(other.page,label+'-map');

    // The private calendar address works without signing in, until the person ends it.
    await other.page.goto(base+'/calendario/subscrever');
    await other.page.getByRole('button',{name:'Criar endereço'}).click();
    const address=await other.page.locator('#feed-link').inputValue(),outside=await browser.newContext();
    const feed=await outside.request.get(address);
    assert.equal(feed.status(),200);
    assert((await feed.text()).includes('SUMMARY:'+meeting),'The private calendar must include the meeting');
    await other.page.getByRole('button',{name:'Deixar de partilhar'}).click();
    await told(other.page,'O endereço deixou de funcionar.');
    assert.equal((await outside.request.get(address)).status(),404);
    await outside.close();
    assert.equal((await other.page.goto(base+'/picagens/equipa')).status(),403);
    assert.deepEqual(other.failures.filter(text=>!text.includes('403')),[],name+' script errors');
  } finally {await other.context.close();}

  // The administrator sees the reply and closes the month, which then refuses changes.
  await page.goto(event);
  await page.locator('.record-side .entry-row').filter({hasText:person}).getByText('Vou',{exact:true}).waitFor();
  await capture(page,label+'-event');
  await page.goto(base+'/picagens/equipa?mes='+month);
  await capture(page,label+'-team');
  await page.getByRole('link',{name:person,exact:true}).click();
  await page.getByRole('button',{name:'Fechar o mês'}).click();
  await told(page,'Mês fechado.');
  await capture(page,label+'-sheet');
  await page.goto(base+'/picagens/nova');
  await page.locator('[name=user_id]').selectOption({label:person});
  await page.locator('[name=start]').fill(month+'-06T09:00');
  await page.locator('[name=end]').fill(month+'-06T17:00');
  await page.locator('[name=reason]').fill('Depois de fechar');
  await save(page);
  await told(page,'Um administrador tem de o reabrir primeiro.');
}

async function notices(browser,page,name,phone) {
  const size=phone?'phone':'desktop',label=name+'-notices-'+size,me='notice-'+name+'-'+size,person='Synthetic '+me,task='Rever o guia '+size+' '+name;
  // Someone gives a task. The administrator is told about the last week, and reads the report.
  await page.goto(base+'/a-fazer/nova');
  await page.locator('#title').fill(task);
  await page.locator('#assignee_id').selectOption({label:person});
  await page.locator('#priority').selectOption('alta');
  await page.locator('#due_on').fill(day(0));
  await save(page);
  await page.locator('h1').getByText(task).waitFor();

  const other=await open(browser,{viewport:page.viewportSize(),colorScheme:phone?'light':'dark'},me);
  try {
    // The bell counts what is new. On a phone it is under "Mais".
    if(phone) {
      await other.page.locator('.nav-unread').waitFor();
      await other.page.locator('.nav-more > summary').click();
      await other.page.locator('.menu-phone').getByRole('link',{name:'Notificações',exact:false}).click();
    } else await other.page.locator('.header-tools').getByRole('link',{name:/^Notificações: \d+ por ler$/}).click();
    await other.page.locator('.notice-list').getByText('Synthetic admin deu-lhe uma tarefa: '+task).waitFor();
    await capture(other.page,label+'-list');
    await other.page.getByRole('link',{name:'Tarefa para',exact:false}).click();
    await other.page.locator('h1').getByText(task).waitFor();
    await other.page.goto(base+'/notificacoes/');
    assert.equal(await other.page.locator('.notice-list .is-unread').filter({hasText:task}).count(),0,'Opening the task reads everything about it');
    await other.page.goto(base+'/notificacoes/escolher');
    await other.page.getByLabel('Convites para eventos',{exact:true}).uncheck();
    await save(other.page);
    await told(other.page,'Escolha guardada.');

    // Search finds the task by part of its name, without accents or capitals.
    if(phone) {await other.page.locator('.nav-more > summary').click();await other.page.locator('.menu-phone').getByRole('link',{name:'Pesquisar',exact:true}).click();}
    else await other.page.locator('.header-tools').getByRole('link',{name:'Pesquisar',exact:true}).click();
    await other.page.locator('main [name=q]').fill('GUIA '+size+' '+name);
    await other.page.locator('main').getByRole('button',{name:'Pesquisar',exact:true}).click();
    await other.page.locator('.search-results').getByRole('link',{name:task,exact:true}).waitFor();
    await capture(other.page,label+'-search');

    // Filters kept under a name.
    await other.page.goto(base+'/a-fazer/');
    await other.page.locator('.filters [name=prioridade]').selectOption('alta');
    await other.page.getByRole('button',{name:'Filtrar',exact:true}).click();
    await other.page.getByText('Guardar estes filtros',{exact:true}).click();
    await other.page.locator('#filter-name').fill('Urgentes');
    await other.page.locator('.keep-filters').getByRole('button',{name:'Guardar',exact:true}).click();
    await told(other.page,'Filtros guardados.');
    await other.page.goto(base+'/a-fazer/');
    await other.page.locator('.kept-filters').getByRole('link',{name:'Urgentes',exact:true}).click();
    assert.equal(await other.page.locator('.filters [name=prioridade]').inputValue(),'alta');
    await capture(other.page,label+'-filters');
    const replacement=await other.context.newPage();
    await replacement.goto(base+'/a-fazer/?prioridade=urgente');
    await replacement.getByText('Guardar estes filtros',{exact:true}).click();
    await replacement.locator('#filter-name').fill('Urgentes');
    await replacement.locator('.keep-filters').getByRole('button',{name:'Guardar',exact:true}).click();
    await told(replacement,'Filtros guardados.');
    await replacement.close();
    await other.page.getByRole('button',{name:'Apagar o filtro guardado «Urgentes»'}).click();
    await other.page.getByRole('heading',{name:'Registo alterado'}).waitFor();
    await other.page.getByRole('link',{name:'Abrir a página de novo'}).click();
    assert.equal(await other.page.locator('.filters [name=prioridade]').inputValue(),'urgente');
    await other.page.getByRole('button',{name:'Apagar o filtro guardado «Urgentes»'}).click();
    await told(other.page,'Filtro apagado.');

    // A hidden card leaves the home page until it is wanted again.
    await other.page.goto(base+'/');
    await other.page.getByRole('heading',{name:'Horas por dia',exact:true}).waitFor();
    await other.page.getByRole('link',{name:'Escolher os cartões desta página'}).click();
    await other.page.getByLabel('Horas por dia',{exact:true}).uncheck();
    await save(other.page);
    await other.page.getByRole('heading',{name:'As minhas tarefas',exact:true}).waitFor();
    assert.equal(await other.page.getByRole('heading',{name:'Horas por dia',exact:true}).count(),0);
    await capture(other.page,label+'-home');
    assert.equal((await other.page.goto(base+'/gestao/historico')).status(),403);
    assert.deepEqual(other.failures.filter(text=>!text.includes('403')),[],name+' script errors');
  } finally {await other.context.close();}

  await page.goto(base+'/gestao/semana');
  await page.locator('.report-table').getByRole('link',{name:person,exact:true}).waitFor();
  await page.getByRole('button',{name:'Imprimir',exact:true}).waitFor();
  await capture(page,label+'-week');
  await page.goto(base+'/gestao/historico?area=projetos');
  await page.locator('.change-page').getByRole('link',{name:'«'+task+'»',exact:true}).first().waitFor();
  await capture(page,label+'-changes');
}

async function withoutScript(browser,name) {
  const {context,page}=await open(browser,{viewport:{width:390,height:844},javaScriptEnabled:false},'seller');
  try {
    await page.goto(base+'/organizacoes/importar');
    const organisation='Clínica importada '+name;
    const preview=async (choice,extraHeader='')=>{
      const csv='Organização;Contacto;Email;Não contactar'+extraHeader+'\n'+organisation+';Ana;ana@example.invalid;\n\n'+organisation+';Ana;ana@example.invalid;'+choice+'\n';
      await page.locator('#file').setInputFiles({name:'lista.csv',mimeType:'text/csv',buffer:Buffer.from(csv)});
      await page.getByRole('button',{name:'Ver o que vai ser criado'}).click();
    };
    await preview(';sim');
    await page.getByText('A linha 4 tem mais colunas do que o cabeçalho.').first().waitFor();
    await preview(';sim',';');
    await page.getByText('A linha 4 tem dados na coluna 5, que não tem título.').first().waitFor();
    await preview('sm');
    await page.getByText('Na linha 4, indique sim ou não em «Não contactar»').first().waitFor();
    await preview('sim');
    await page.locator('.data-table').getByText('Não contactar',{exact:true}).waitFor();
    await page.getByRole('button',{name:'Importar',exact:true}).click();
    await told(page,'Importação concluída: 1 organizações e 1 contactos novos.');
    await page.getByRole('link',{name:organisation,exact:true}).click();
    await page.locator('#contactos').getByText('Ana',{exact:true}).first().waitFor();
    await page.locator('#contactos').getByText('Não contactar',{exact:true}).waitFor();
    assert.equal(await page.locator('#contactos a[href^="mailto:"]').count(),0);
    await page.goto(base+'/subscricoes/planos/novo');
    await page.locator('#name').fill('Simples '+name);
    await page.locator('#yearly').fill('1200');
    await save(page);
    await told(page,'Plano guardado.');
    await page.goto(base+'/subscricoes/nova');
    await page.locator('#organisation_id').selectOption({label:organisation});
    await page.locator('#plan_id').selectOption({label:'Simples '+name+' · 1\u00a0200,00\u00a0€ por ano'});
    await page.locator('#interval').selectOption('anual');
    await page.locator('#starts_on').fill(day(-320));
    await save(page);
    await told(page,'Subscrição guardada.');
    await page.getByRole('button',{name:'Vai renovar',exact:true}).click();
    await told(page,'Renovação de ');
    await page.getByText('Confirmada',{exact:true}).waitFor();
    await page.locator('#pagamentos').getByRole('button',{name:'Recebido hoje'}).click();
    await told(page,'Pagamento marcado como recebido hoje.');
    await page.goto(base+'/projetos/novo');
    await page.locator('#name').fill('Sem script '+name);
    await save(page);
    await told(page,'Projeto guardado.');
    await page.locator('.record-header').getByRole('link',{name:'+ Nova tarefa'}).click();
    await page.locator('#title').fill('Tarefa '+name);
    await save(page);
    const card=page.locator('.board-card').filter({hasText:'Tarefa '+name});
    await card.locator('.board-move summary').click();
    await card.locator('[name=status]').selectOption('emcurso');
    await card.getByRole('button',{name:'Mudar',exact:true}).click();
    await told(page,'está agora em Em curso');
    await page.goto(base+'/tarefas/semana');
    const existingHours=page.locator('.week-grid tbody tr').filter({hasText:'Tarefa '+name}).locator('.week-cell input:not([type=hidden])').first();
    const extraHours=page.locator('.week-new .week-cell input:not([type=hidden])').first();
    await existingHours.fill('2');
    await extraHours.fill('1:30');
    await page.getByRole('button',{name:'Guardar semana'}).click();
    await page.getByText('Indique o título da tarefa.').waitFor();
    assert.equal(await existingHours.inputValue(),'2');
    assert.equal(await extraHours.inputValue(),'1:30');
    await page.locator('.week-new [aria-invalid=true]').fill('Contacto '+name);
    await page.getByRole('button',{name:'Guardar semana'}).click();
    await told(page,'Semana guardada.');
    await page.goto(base+'/equipa/os-meus-dados');
    await page.locator('#emergency_name').fill('Contacto '+name);
    await page.locator('#emergency_phone').fill('910 000 000');
    await save(page);
    await told(page,'Os seus dados foram guardados.');
    await page.getByRole('link',{name:'+ Nova formação'}).click();
    await page.locator('#title').fill('Curso '+name);
    await page.locator('#file').setInputFiles(pdf);
    await save(page);
    await told(page,'Formação guardada.');
    await page.locator('#formacao').getByRole('link',{name:'Certificado Curso '+name}).waitFor();
    await page.goto(base+'/calendario/evento/novo');
    await page.locator('[name=title]').fill('Semanal '+name);
    const firstMeeting=day(400);
    await page.locator('[name=start]').fill(firstMeeting+'T10:00');
    await page.locator('[name=repeats]').selectOption('semanal');
    await page.locator('.guest-list summary').click();
    await page.locator('.guest-list').getByLabel('Synthetic colleague',{exact:true}).check();
    await page.getByRole('button',{name:'Criar',exact:true}).click();
    await told(page,'Evento criado.');
    const stale=await context.newPage();
    await stale.goto(page.url());
    assert.equal(await stale.locator('.turn-list [name=day]').first().inputValue(),firstMeeting);
    const nextMeeting=await stale.locator('.turn-list [name=day]').nth(1).inputValue();
    await page.getByRole('button',{name:'Cancelar só este dia'}).first().click();
    await told(page,'Este dia foi cancelado.');
    assert.equal(await page.locator('.back-link').getAttribute('href'),'/calendario/?data='+nextMeeting);
    await stale.getByRole('button',{name:'Cancelar só este dia'}).first().click();
    await stale.getByRole('heading',{name:'Registo alterado'}).waitFor();
    await stale.getByRole('link',{name:'Abrir a página de novo'}).click();
    await stale.getByRole('button',{name:'Repor'}).waitFor();
    await stale.close();
    await page.getByRole('button',{name:'Repor'}).click();
    await told(page,'Este dia voltou ao calendário.');
    await page.getByRole('button',{name:'Apagar todas as vezes'}).click();
    await told(page,'Evento apagado.');
    await page.goto(base+'/organizacoes/');
    await page.locator('.filters [name=q]').fill('Ação '.repeat(35));
    await page.getByRole('button',{name:'Filtrar',exact:true}).click();
    await page.getByText('Encurte a pesquisa ou retire um filtro',{exact:false}).waitFor();
    assert.equal(await page.locator('.keep-filters').count(),0);
    await page.locator('.filters [name=q]').fill('importada '+name);
    await page.getByRole('button',{name:'Filtrar',exact:true}).click();
    await page.getByText('Guardar estes filtros',{exact:true}).click();
    await page.locator('#filter-name').fill('Importadas '+name);
    await page.locator('.keep-filters').getByRole('button',{name:'Guardar',exact:true}).click();
    await told(page,'Filtros guardados.');
    await page.goto(base+'/pesquisar/');
    await page.locator('main [name=q]').fill('importada '+name);
    await page.locator('main').getByRole('button',{name:'Pesquisar',exact:true}).click();
    await page.locator('.search-results').getByRole('link',{name:organisation,exact:true}).waitFor();
    await page.goto(base+'/notificacoes/');
    await page.getByRole('heading',{name:'Notificações',exact:true}).waitFor();
  } finally {await context.close();}
}

// The code that an authenticator app shows for this key.
function appCode(key,ahead=0) {
  const letters='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567',bits=[...key.replace(/\s/g,'')].map(letter=>letters.indexOf(letter).toString(2).padStart(5,'0')).join('');
  const step=Buffer.alloc(8);step.writeBigUInt64BE(BigInt(Math.floor(Date.now()/30000)+ahead));
  const digest=crypto.createHmac('sha1',Buffer.from(bits.match(/.{8}/g).map(byte=>parseInt(byte,2)))).update(step).digest(),start=digest[19]&15;
  return String((digest.readUInt32BE(start)&0x7fffffff)%1e6).padStart(6,'0');
}
// A new colleague from a file to a protected account, and what is erased long after they leave. On the phone, the colleague has no JavaScript.
async function accounts(browser,page,engine,phone) {
  const key=engine+(phone?'phone':'desktop'),name='Nova '+key,email='nova-'+key+'@example.invalid',password='synthetic-colleague-password';
  await page.goto(base+'/admin/utilizadores/importar');
  await page.locator('#file').setInputFiles({name:'equipa.csv',mimeType:'text/csv',buffer:Buffer.from(`Nome;Email;Função\n${name};${email};Investigação\n`)});
  await page.getByRole('button',{name:'Ver o que vai ser criado'}).click();
  await page.getByRole('button',{name:'Criar contas'}).click();
  await told(page,'Contas criadas: 1.');
  const link=await page.locator('.link-row',{hasText:email}).locator('input').inputValue();
  assert(link.startsWith(base+'/entrar/'));
  await capture(page,key+'-links');

  const colleague=await browser.newContext({viewport:page.viewportSize(),javaScriptEnabled:!phone,reducedMotion:'reduce'});
  try {
    const own=await colleague.newPage();own.setDefaultTimeout(12000);
    const enter=async()=>{await own.goto(base+'/login');await own.locator('[name=email]').fill(email);await own.locator('[name=password]').fill(password);await own.getByRole('button',{name:'Entrar',exact:true}).click();};
    await own.goto(link);
    await own.locator('[name=new_password]').fill(password);
    await own.locator('[name=confirm_password]').fill(password);
    await own.getByRole('button',{name:'Guardar',exact:true}).click();
    await told(own,'Palavra-passe guardada.');
    assert.equal((await own.goto(link)).status(),410,'A link works once');
    await enter();
    await own.waitForURL(base+'/');
    await own.goto(base+'/perfil/dois-passos');
    await own.locator('[name=current_password]').fill(password);
    await own.getByRole('button',{name:'Continuar',exact:true}).click();
    const image=await own.locator('.qr svg').boundingBox();
    assert(image.width>=200 && Math.abs(image.width-image.height)<2,'The image to read with the phone is whole');
    const setup=await own.locator('.setup-key').textContent();
    await own.locator('#code').fill(appCode(setup));
    await own.getByRole('button',{name:'Ativar',exact:true}).click();
    await told(own,'Entrada em dois passos ativada.');
    assert.equal(await own.locator('.recovery-codes code').count(),8);
    const spare=await own.locator('.recovery-codes code').first().textContent();
    await colleague.clearCookies();
    await enter();
    await own.locator('[name=code]').fill(appCode(setup,1));
    await own.getByRole('button',{name:'Entrar',exact:true}).click();
    await own.waitForURL(base+'/');
    await colleague.clearCookies();
    await enter();
    await own.locator('[name=code]').fill(spare);
    await own.getByRole('button',{name:'Entrar',exact:true}).click();
    await own.waitForURL(base+'/');
    await own.goto(base+'/perfil');
    await own.getByText('Esta sessão',{exact:true}).waitFor();
    await own.getByRole('button',{name:'Terminar as outras'}).click();
    await told(own,'As outras sessões terminaram.');
    assert.equal(await own.locator('#sessoes li').count(),1);
    const download=own.waitForEvent('download');
    await own.getByRole('link',{name:'Descarregar',exact:true}).click();
    assert.match((await download).suggestedFilename(),/^os-meus-dados-.*\.zip$/);
    await own.goto(base+'/perfil');
    await capture(own,key+'-profile');
    await own.goto(base+'/');
    await own.locator('form[action="/picagens/entrada"] button').click();
    await own.getByText('A trabalhar desde as',{exact:false}).waitFor();
  } finally {await colleague.close();}

  await page.goto(base+'/admin/utilizadores');
  await page.locator('tr',{hasText:email}).getByRole('link',{name:'Editar'}).click();
  await page.locator('[name=active]').uncheck();
  await page.locator('[name=left_on]').fill('2015-03-31');
  await page.getByRole('button',{name:'Guardar',exact:true}).click();
  await told(page,'Utilizador guardado.');
  await page.goto(base+'/gestao/dados-pessoais');
  await page.getByText('Reveja a cópia antes de a entregar.',{exact:false}).waitFor();
  await page.locator('.entry-row',{hasText:name}).getByRole('link',{name:/Apagar os dados pessoais/}).click();
  await page.getByRole('link',{name:'Corrigir picagem'}).waitFor();
  await capture(page,key+'-erase');
  await page.locator('#email').fill(email);
  await page.getByRole('button',{name:'Apagar os dados pessoais',exact:true}).click();
  await told(page,'Os dados pessoais foram apagados.');
  assert.equal(await page.getByText(name,{exact:true}).count(),0);

  await page.goto(base+'/financas/categorias/nova');
  await page.locator('#name').fill('Categoria '+key);
  await save(page);
  await told(page,'Categoria guardada.');
  await page.goto(base+'/gestao/definicoes');
  await capture(page,key+'-settings');
  if(engine==='chromium' && !phone) { // Settings are one set for everyone, so only one of the four changes them.
    await page.locator('#people_retention_years').fill('6');
    await page.getByRole('button',{name:'Guardar',exact:true}).click();
    await told(page,'Definições guardadas.');
    assert.equal(await page.locator('#people_retention_years').inputValue(),'6');
  }
}

// Who signs in, what they do, and the themes on a computer and on a phone.
const flows=[['seller',(browser,...step)=>customers(...step),'light','dark'],['seller',subscriptions,'dark','light'],['finance',finance,'light','dark'],['worker',projects,'dark','light'],['people',staff,'light','dark'],['admin',time,'dark','light'],['admin',notices,'light','dark'],['admin',accounts,'dark','light']];
async function run(engine,name) {
  const browser=await engine.launch({headless:true});
  const jobs=flows.flatMap(([person,flow,...themes])=>[{width:1440,height:1000},{width:390,height:844}].map((viewport,index)=>async()=>{
    const {context,page,failures}=await open(browser,{viewport,colorScheme:themes[index]},person);
    await flow(browser,page,name,viewport.width<700);
    assert.deepEqual(failures,[],name+' script errors');
    await context.close();
  }));
  jobs.push(()=>withoutScript(browser,name),async()=>{
    const {context,page}=await open(browser,{viewport:{width:1440,height:1000}},'worker');
    assert.equal(await page.getByRole('link',{name:'Organizações'}).count(),0,'Customers are only for people given that area');
    assert.equal((await page.goto(base+'/organizacoes/')).status(),403);
    await context.close();
  });
  // Two at a time. SQLite checks one password after another, so a slow computer would refuse some of many sign-ins at once.
  const work=async()=>{while(jobs.length) await jobs.shift()();};
  try {await Promise.all([work(),work()]);}
  finally {await browser.close();}
}
(async()=>{
  await Promise.all([run(chromium,'chromium'),run(webkit,'webkit')]);
  console.log('PASS: customers from first contact to a closed opportunity, files, subscriptions from trial to cancellation, payments, expense claims, invoices, bank matching, projects from plan to hours worked, a new colleague from record to approved holiday, breaks, office days, half days, a repeating meeting and a month from confirmed to closed, notifications, search, saved filters, hidden cards, the weekly report and the history, a new account from a file to two-step sign-in, sessions, a copy of personal data, erasing someone who left, categories and settings, import, projects, timesheet, own details, events, saved filters and search without JavaScript, and access, in Chromium/WebKit on desktop and phone.');
  console.log('Screenshots: '+artifacts);
})().catch(error=>{console.error(error);process.exitCode=1;});
