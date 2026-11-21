# Preparação Windows no menu de Environments

O proprietário clarificou que cria Windows depois de APX instalado e GUI
funcional. O fluxo normal agora é Environments → Criar → Windows → escolher ISO,
verificar SHA-256 oficial, escolher edição detetada e drivers opcionais por
pasta/ZIP/TAR → usar seleção → espaço/preparação → confirmação de instalação.
A consola anterior fica apenas como ferramenta de administração/recuperação.

A GUI executa um cliente sem privilégios no Hub. Um socket dedicado recebe
bytes dos ficheiros selecionados; não recebe caminhos para abrir no Host. O
backend verifica a identidade do Hub ativo, incluindo durante a transferência e
antes de publicar; um workload é recusado. Importação/verificação/configuração
não expõem ações de disco, instalação ou reinício. A fonte fica ligada ao digest
do preview; mudanças de ISO/edição/drivers exigem verificar novamente o espaço.

O serviço e cliente integram o instalador portátil. A ligação por diretório é
exclusiva do Hub e acompanha sockets substituídos num reinício do serviço.
O serviço é opcional para o arranque gráfico; uma falha não impede usar a GUI.
Transferências têm limites, reserva de espaço, progresso, cancelamento e limpeza
de entradas incompletas. Arquivos de drivers rejeitam traversal, ligações,
ficheiros especiais, colisões de nomes/pastas e profundidade/tamanho excessivos.

Validação: 82 testes de fontes/contratos passaram, 11 novos de media incluídos,
com sockets locais, arquivos sintéticos e chamadas de hardware simuladas.
Qt qmlformat analisou a shell sem alterar ficheiros. Qt qmllint comparado com o
parent retém os avisos de metadados QuickShell, sem diagnósticos novos. Não é
uma alegação de lint global sem avisos nem de execução visual da GUI.
797 fontes do instalador inventariadas; pins da shell correspondem.

Sem serviço iniciado, sem deploy, sem ISO real, GUI nova, VM, Windows, alteração
de partições ou arranque neste PC. Ferramentas Qt existentes no artifact
imutável usadas apenas para análise estática; nenhum pacote instalado.

Seletores baseados na API [Qt Quick Dialogs](https://doc.qt.io/qt-6/qml-qtquick-dialogs-filedialog.html).
Instruções atuais: `docs/portable-native-v4-development.md`.
