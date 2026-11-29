"""Integração opt-in da Etapa 03 com S3 simulado e PostgreSQL descartável.

NATTER_TEST_ETAPA03_SOURCE aponta à raiz que contém os scripts de produção.
NATTER_TEST_PG_BIN aponta ao diretório de executáveis de um PostgreSQL local.
Nenhum URL de conexão existente é aceito pela suíte.
"""

import base64
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import csv
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
from runpy import run_path
import secrets
from shutil import copy2
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import boto3
from sqlalchemy import URL, create_engine, event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

ARQUIVOS_PRODUCAO = (
    "03_validate_2010.py", "03_validate_dimensions.py", "03_reconcile.sql",
    "01_extract.py", "postgres_load.py",
)
TABELAS = {
    "dim_ncm": "co_sh4, descricao",
    "dim_paises": "co_pais, nome_pais",
    "dim_municipios": "co_mun_geo, nome_municipio, sg_uf",
    "fato_exportacoes": "ano, mes, sh4, co_pais, co_mun, kg_liquido, vl_fob",
    "fato_importacoes": "ano, mes, sh4, co_pais, co_mun, kg_liquido, vl_fob",
}
PRODUTOS = ("1005", "1201", "5201")
FLUXOS = (("exportacao", "exportacoes", "EXP"), ("importacao", "importacoes", "IMP"))
ALVO = "exportacoes/EXP_2010_MUN.csv"


class FalhaAposInsercao(RuntimeError):
    pass


def comando(args):
    # Evita que o servidor em segundo plano mantenha um pipe de pg_ctl aberto.
    with tempfile.TemporaryFile() as saida:
        try:
            subprocess.run(
                [str(arg) for arg in args], check=True, stdin=subprocess.DEVNULL,
                stdout=saida, stderr=subprocess.STDOUT, timeout=60,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as erro:
            saida.seek(0)
            raise RuntimeError(saida.read().decode(errors="replace")) from erro


def carregar_modulo(nome, caminho):
    spec = importlib.util.spec_from_file_location(nome, caminho)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def csv_latin1(cabecalho, linhas):
    saida = io.StringIO(newline="")
    escritor = csv.writer(saida, delimiter=";", quoting=csv.QUOTE_ALL)
    escritor.writerow(cabecalho)
    escritor.writerows(linhas)
    return saida.getvalue().encode("latin-1")


class S3Fixture:
    def __init__(self, objetos):
        self.objetos = objetos

    def head_object(self, *, Bucket, Key, **opcoes):
        if Bucket != "qa-etapa03" or not Key.startswith("fixture/"):
            raise AssertionError(f"Destino S3 inesperado: {Bucket}/{Key}")
        dados = self.objetos[Key.removeprefix("fixture/")]
        sha = hashlib.sha256(dados).digest()
        return {
            "ContentLength": len(dados),
            "ETag": f'"{hashlib.md5(dados, usedforsecurity=False).hexdigest()}"',
            "VersionId": sha.hex(),
            "ChecksumSHA256": base64.b64encode(sha).decode("ascii"),
            "ChecksumType": "FULL_OBJECT",
        }

    def get_object(self, *, Bucket, Key, **opcoes):
        return {
            **self.head_object(Bucket=Bucket, Key=Key, **opcoes),
            "Body": io.BytesIO(self.objetos[Key.removeprefix("fixture/")]),
        }


def criar_lote(scripts, raiz, execucao):
    extracao = run_path(str(scripts / "01_extract.py"))
    cabecalhos = extracao["CABECALHOS_MESTRES"]
    objetos = {
        "dados_mestres/NCM_SH.csv": csv_latin1(cabecalhos["NCM_SH.csv"], [
            [sh4 + "10", nome, nome, nome, sh4, nome, nome, nome,
             sh4[:2], nome, nome, nome, "I", "Produtos", "Productos", "Products"]
            for sh4, nome in zip(PRODUTOS, ("Milho", "Soja", "Algodão"), strict=True)
        ]),
        "dados_mestres/PAIS.csv": csv_latin1(cabecalhos["PAIS.csv"], [
            ("000", "000", "ZZZ", "Não Definido", "Undefined", "Indefinido"),
            ("001", "001", "AAA", "País A", "Country A", "País A"),
        ]),
        "dados_mestres/UF_MUN.csv": csv_latin1(cabecalhos["UF_MUN.csv"], [
            ("5103403", "CUIABÁ", "Cuiabá", "MT"),
            ("5107925", "OUTRO", "Outro", "MT"),
            ("9300000", "EXTERIOR", "Exterior", "EX"),
            ("9999999", "MUNICÍPIO NÃO DECLARADO", "Município Não Declarado", "ND"),
        ]),
    }
    referencia = []
    for ano in range(2010, 2027):
        for fluxo, pasta, sigla in FLUXOS:
            linhas = []
            for i, sh4 in enumerate(PRODUTOS, 1):
                kg, fob = i * 10, i * 100 + ano
                linhas.append((ano, "01", sh4, "001", "MT", "5103403", kg, fob))
                referencia.append({
                    "ano": ano, "fluxo": fluxo, "SH4": sh4, "registros": 1,
                    "kg_liquido": kg, "vl_fob": fob, "ausente": False,
                    "linhas_com_chave_vazia": 0, "kg_invalidos": 0, "fob_invalidos": 0,
                })
            # Permite modificar bytes e cobertura da origem mantendo iguais
            # os 102 agregados dos produtos selecionados.
            linhas.append((ano, "01", "9999", "001", "MT", "5103403", 90, 90))
            objetos[f"{pasta}/{sigla}_{ano}_MUN.csv"] = csv_latin1(
                extracao["CABECALHO_MUNICIPAL"], linhas,
            )
    caminho = raiz / "data" / "validacao_bloco_c" / execucao / "resumo_sh4.jsonl"
    caminho.parent.mkdir(parents=True)
    conteudo = "".join(json.dumps(linha) + "\n" for linha in referencia).encode()
    caminho.write_bytes(conteudo)
    return objetos, hashlib.sha256(conteudo).hexdigest()


class PostgresEtapa03Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pg_bin = os.getenv("NATTER_TEST_PG_BIN")
        origem = os.getenv("NATTER_TEST_ETAPA03_SOURCE")
        if not pg_bin or not origem:
            raise unittest.SkipTest("Defina NATTER_TEST_PG_BIN e NATTER_TEST_ETAPA03_SOURCE.")
        cls.parte_teste = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="natter-etapa03-")))
        cls.scripts = cls.parte_teste / "codigo" / "scripts"
        cls.scripts.mkdir(parents=True)
        fonte = Path(origem) / "scripts"
        for nome in ARQUIVOS_PRODUCAO:
            copy2(fonte / nome, cls.scripts / nome)
        if (fonte / "lote_manifesto.py").is_file():
            copy2(fonte / "lote_manifesto.py", cls.scripts / "lote_manifesto.py")
        cls.iniciar_cluster(Path(pg_bin))

    @classmethod
    def iniciar_cluster(cls, pg_bin):
        extensao = ".exe" if os.name == "nt" else ""
        cluster = cls.parte_teste / "cluster"
        senha = secrets.token_hex(24)
        arquivo_senha = cls.parte_teste / "senha"
        arquivo_senha.write_text(senha + "\n", encoding="ascii")
        with socket.socket() as porta_livre:
            porta_livre.bind(("127.0.0.1", 0))
            porta = porta_livre.getsockname()[1]
        comando([
            pg_bin / ("initdb" + extensao), "-D", cluster, "--auth=scram-sha-256",
            "--username=natter_teste", f"--pwfile={arquivo_senha}", "--encoding=UTF8", "--locale=C",
        ])
        arquivo_senha.unlink()
        controle = [pg_bin / ("pg_ctl" + extensao), "-D", cluster, "-w", "-t", "20"]

        def desligar():
            if (cluster / "postmaster.pid").exists():
                comando(controle + ["stop", "-m", "fast"])

        cls.addClassCleanup(desligar)
        comando(controle + [
            "-l", cls.parte_teste / "postgres.log", "-o", f"-h 127.0.0.1 -p {porta}", "start",
        ])
        cls.url = URL.create(
            "postgresql+psycopg", username="natter_teste", password=senha,
            host="127.0.0.1", port=porta, database="postgres",
        )

    def setUp(self):
        self.raiz = self.parte_teste / self._testMethodName
        self.raiz.mkdir()
        self.enterContext(patch.object(sys, "path", [str(self.scripts), *sys.path]))
        modulos = ("lote_manifesto", "postgres_load")
        anteriores = {nome: sys.modules[nome] for nome in modulos if nome in sys.modules}

        def restaurar_modulos():
            for nome in modulos:
                sys.modules.pop(nome, None)
            sys.modules.update(anteriores)

        self.addCleanup(restaurar_modulos)
        for nome in modulos:
            sys.modules.pop(nome, None)
        self.validar = carregar_modulo("qa_validar_etapa03", self.scripts / "03_validate_2010.py")
        self.carga = carregar_modulo("postgres_load", self.scripts / "postgres_load.py")
        sys.modules["postgres_load"] = self.carga
        objetos, sha = criar_lote(self.scripts, self.raiz, self.validar.EXECUCAO)
        self.s3 = S3Fixture(objetos)
        self.enterContext(patch.object(self.validar, "RAIZ", self.raiz))
        self.enterContext(patch.object(self.validar, "SHA256", sha))
        self.enterContext(patch.object(boto3, "client", return_value=self.s3))
        self.enterContext(patch.object(boto3.session.Session, "client", return_value=self.s3))
        self.enterContext(patch.dict(os.environ, {
            "NATTER_S3_BUCKET": "qa-etapa03", "NATTER_S3_PREFIX": "fixture",
            "NATTER_AWS_REGION": "sa-east-1",
        }))
        nome_db = "qa_" + secrets.token_hex(8)
        admin = create_engine(self.url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
        try:
            with admin.connect() as con:
                con.exec_driver_sql(f"CREATE DATABASE {nome_db}")
        finally:
            admin.dispose()
        self.engine = create_engine(self.url.set(database=nome_db), poolclass=NullPool)
        self.addCleanup(self.engine.dispose)
        self.enterContext(patch.object(self.carga, "BANCO", nome_db))
        self.criador = self.enterContext(patch.object(self.carga, "create_engine", return_value=self.engine))

    def cli(self, modo, *opcoes):
        saida = io.StringIO()
        self.saida = saida
        with ExitStack() as contexto:
            argumentos = ["03_validate_2010.py", "--lote-completo", modo, *map(str, opcoes)]
            contexto.enter_context(patch.object(sys, "argv", argumentos))
            contexto.enter_context(redirect_stdout(saida))
            contexto.enter_context(redirect_stderr(saida))
            self.validar.main()
        return saida.getvalue()

    def tabelas_presentes(self):
        with self.engine.connect() as con:
            return set(con.exec_driver_sql("""
                SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'public'
            """).scalars())

    def publicar(self):
        saida = self.cli("--carregar-postgres")
        self.assertRegex(saida, r"postgresql['\"]:\s*102")
        self.assertIn("510 comparações", saida)
        self.assertTrue(TABELAS.keys() <= self.tabelas_presentes())
        self.criador.assert_called()

    def snapshot(self, con):
        for tabela, colunas in TABELAS.items():
            con.exec_driver_sql(f"CREATE TEMP TABLE antes_{tabela} AS SELECT {colunas} FROM public.{tabela}")
        con.commit()

    def diferencas(self, con):
        return {
            tabela: tuple(con.exec_driver_sql(f"""
                SELECT
                    (SELECT COUNT(*) FROM (
                        SELECT {colunas} FROM pg_temp.antes_{tabela}
                        EXCEPT ALL SELECT {colunas} FROM public.{tabela}
                    ) removidas),
                    (SELECT COUNT(*) FROM (
                        SELECT {colunas} FROM public.{tabela}
                        EXCEPT ALL SELECT {colunas} FROM pg_temp.antes_{tabela}
                    ) inseridas)
            """).one())
            for tabela, colunas in TABELAS.items()
        }

    def test_primeira_carga_consulta_destino_antes_do_commit(self):
        agregar = self.carga.agregar_destino
        consultas = []

        def observar(con, duck):
            self.assertIsNotNone(con.exec_driver_sql("SELECT txid_current_if_assigned()").scalar_one())
            for _, tabela in self.carga.FATOS.items():
                nome = tabela.name
                consultas.append(con.exec_driver_sql(f"SELECT COUNT(*) FROM public.{nome}").scalar_one())
            self.assertFalse(TABELAS.keys() & self.tabelas_presentes())
            return agregar(con, duck)

        with patch.object(self.carga, "agregar_destino", side_effect=observar):
            self.publicar()
        self.assertEqual(consultas, [51, 51])
        with self.engine.connect() as con:
            self.assertEqual(con.exec_driver_sql("SELECT COUNT(*) FROM public.fato_exportacoes").scalar_one(), 51)

    def test_rollback_real_apos_insercao_comprovada(self):
        inserir = self.carga.inserir_lotes
        escritas = []

        def falhar_apos_fato(con, tabela, origem):
            inserir(con, tabela, origem)
            if tabela.name == "fato_exportacoes":
                escritas.append(con.exec_driver_sql("SELECT COUNT(*) FROM public.fato_exportacoes").scalar_one())
                raise FalhaAposInsercao("falha de teste depois de inserir fatos")

        with patch.object(self.carga, "inserir_lotes", side_effect=falhar_apos_fato):
            with self.assertRaisesRegex(FalhaAposInsercao, "depois de inserir fatos"):
                self.cli("--carregar-postgres")
        self.assertEqual(escritas, [3])
        self.assertEqual(self.tabelas_presentes(), set())

    def test_conferencia_le_destino_em_read_only_e_preserva_as_cinco_tabelas(self):
        self.publicar()
        modos = []
        escritas = []

        def observar(con, cursor, sql, parametros, contexto, muitos):
            inicio = sql.lstrip().split(maxsplit=1)[0].upper()
            if inicio not in {"SELECT", "SHOW", "SET", "WITH", "BEGIN"}:
                escritas.append(inicio)
            if inicio in {"SELECT", "WITH"} and "fato_" in sql.lower():
                with cursor.connection.cursor() as controle:
                    controle.execute("SHOW transaction_read_only")
                    modos.append(controle.fetchone()[0])

        with self.engine.connect() as con:
            self.snapshot(con)
            event.listen(self.engine, "before_cursor_execute", observar)
            try:
                saida = self.cli("--conferir-postgres")
            finally:
                event.remove(self.engine, "before_cursor_execute", observar)
            self.assertRegex(saida, r"postgresql['\"]:\s*102")
            self.assertIn("510 comparações", saida)
            self.assertTrue(modos, "A conferência não consultou as tabelas fato.")
            self.assertEqual(set(modos), {"on"})
            self.assertEqual(escritas, [])
            self.assertEqual(self.diferencas(con), dict.fromkeys(TABELAS, (0, 0)))
            with self.assertRaises(DBAPIError) as bloqueada, self.engine.begin() as somente_leitura:
                somente_leitura.exec_driver_sql("SET TRANSACTION READ ONLY")
                somente_leitura.exec_driver_sql("UPDATE public.fato_exportacoes SET vl_fob = vl_fob + 1")
            self.assertEqual(bloqueada.exception.orig.sqlstate, "25006")
            self.assertEqual(self.diferencas(con), dict.fromkeys(TABELAS, (0, 0)))

    def conferir_reprovado(self, *opcoes):
        try:
            self.cli("--conferir-postgres", *opcoes)
        except (ValueError, SystemExit) as erro:
            diagnostico = self.saida.getvalue() + str(erro)
            self.assertNotIn("unrecognized arguments", diagnostico)
            self.assertNotEqual(getattr(erro, "code", None), 0)
            return diagnostico
        self.fail("A conferência aprovou um lote ou destino diferente.")

    def test_conferencia_reprova_troca_de_chave_com_agregados_iguais(self):
        self.publicar()
        with self.engine.connect() as con:
            self.snapshot(con)
            antes = con.exec_driver_sql("""
                SELECT ano, sh4, COUNT(*), SUM(kg_liquido), SUM(vl_fob)
                FROM public.fato_exportacoes GROUP BY ano, sh4 ORDER BY ano, sh4
            """).all()
            con.exec_driver_sql("""
                UPDATE public.fato_exportacoes SET co_mun='5107925'
                WHERE ano=2010 AND sh4='1005'
            """)
            con.commit()
            depois = con.exec_driver_sql("""
                SELECT ano, sh4, COUNT(*), SUM(kg_liquido), SUM(vl_fob)
                FROM public.fato_exportacoes GROUP BY ano, sh4 ORDER BY ano, sh4
            """).all()
            self.assertEqual(antes, depois)
            esperado = dict(dict.fromkeys(TABELAS, (0, 0)), fato_exportacoes=(1, 1))
            self.assertEqual(self.diferencas(con), esperado)
            diagnostico = self.conferir_reprovado()
            self.assertIn("fato_exportacoes: {'ausentes': 1, 'extras': 1}", diagnostico)
            self.assertEqual(self.diferencas(con), esperado)

    def test_conferencia_reprova_captura_alterada_fora_do_recorte(self):
        self.publicar()
        evidencia_path = self.raiz / "evidencia.json"
        self.cli("--conferir-postgres", "--saida-evidencia", evidencia_path)
        evidencia = json.loads(evidencia_path.read_text(encoding="utf-8"))
        self.assertEqual(evidencia["resultado"], "equivalência dos dados preparados")
        self.assertEqual(evidencia["grupos_postgresql"], 102)
        self.assertEqual(evidencia["comparacoes_integradas"], 510)
        self.assertEqual(
            evidencia["comparacao_exata"],
            {tabela: {"ausentes": 0, "extras": 0} for tabela in TABELAS},
        )
        historico = self.raiz / "manifesto-historico.json"
        historico.write_text(json.dumps(evidencia["manifesto"]), encoding="utf-8")
        self.assertIn(
            "lote já aplicado",
            self.cli("--conferir-postgres", "--manifesto-historico", historico),
        )
        original = self.s3.objetos[ALVO]
        linhas = original.splitlines(keepends=True)
        mesmo_tamanho = original.replace(b'"90";"90"', b'"90";"91"')
        self.assertEqual(len(mesmo_tamanho), len(original))
        self.assertNotEqual(mesmo_tamanho, original)
        with self.engine.connect() as con:
            self.snapshot(con)
            for nome, alterado in (
                ("mesmo tamanho", mesmo_tamanho),
                ("truncado com cabeçalho", b"".join(linhas[:-1])),
                ("mistura de versão em outro ano e fluxo", None),
            ):
                with self.subTest(caso=nome):
                    alvo = ALVO if alterado is not None else "importacoes/IMP_2012_MUN.csv"
                    antes = self.s3.objetos[alvo]
                    self.s3.objetos[alvo] = (
                        alterado if alterado is not None else antes.replace(b'"90";"90"', b'"91";"90"')
                    )
                    try:
                        self.assertNotEqual(self.s3.objetos[alvo], antes)
                        diagnostico = self.conferir_reprovado("--manifesto-historico", historico)
                        self.assertIn("O manifesto histórico informado diverge", diagnostico)
                        self.assertEqual(self.diferencas(con), dict.fromkeys(TABELAS, (0, 0)))
                    finally:
                        self.s3.objetos[alvo] = antes


if __name__ == "__main__":
    unittest.main()
