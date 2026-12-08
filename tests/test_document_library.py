"""Visitor reading uses real PDF extraction with synthetic document fixtures."""
import pymupdf
import pytest
from streamlit.testing.v1 import AppTest
from gasops_app import document_page as desk
from gasops_app.document_archive import ArchiveConfig,ArchiveError

SCRIPT="from gasops_app.document_page import document_page\ndocument_page(visitor_first=True)"


def pdf(*pages):
    with pymupdf.open() as doc:
        for text in pages:doc.new_page().insert_text((40,80),text)
        return doc.tobytes()


@pytest.fixture
def library(monkeypatch,tmp_path):
    monkeypatch.setattr(desk,"ROOT",tmp_path)
    monkeypatch.setattr(desk,"_archive_config",lambda:None)
    folder=tmp_path/"data"/"public-regulatory"
    folder.mkdir(parents=True)
    (folder/"rete.pdf").write_bytes(pdf("Bilanciamento commerciale. Garanzie economiche.","Corrispettivo di sbilanciamento."))
    desk._public_local.clear();desk._public_index.clear()
    yield folder
    desk._public_local.clear();desk._public_index.clear()


def topic(app,label):
    return next(widget for widget in app.get("button_group") if widget.key==desk.LIBRARY_TOPIC).set_value(label).run()


def submit(app,text):
    app.text_input(key=desk.LIBRARY_QUERY).set_value(text)
    return next(button for button in app.button if button.label=="Cerca").click().run()


def test_landing_reads_only_manifest_and_requires_no_setup(library,monkeypatch):
    def forbidden(*args,**kwargs):raise AssertionError("No index, AI or remote read on landing")
    for name in ("build","_read_remote","reasoner","_admin_panel"):
        monkeypatch.setattr(desk,name,forbidden)
    app=AppTest.from_string(SCRIPT).run()
    assert not app.exception and desk.STATE not in app.session_state
    assert not app.get("file_uploader") and not app.radio
    assert not any(button.label in ("Apri PDF pubblici","Aggiorna archivio pubblico") for button in app.button)
    assert len(app.get("button_group"))==1 and "vigenza" in " ".join(c.value for c in app.caption)
    assert app.button(key="library_read_rete.pdf")


def test_topic_opens_pdf_evidence_once_and_search_reuses_index(library,monkeypatch):
    original=desk.build;calls=[]
    monkeypatch.setattr(desk,"build",lambda inputs:calls.append(len(inputs)) or original(inputs))
    app=AppTest.from_string(SCRIPT).run()
    topic(app,"Bilanciamento")
    assert not app.exception and calls==[1]
    cached=app.session_state[desk.STATE]
    query,hits=cached["library_search_result"]
    assert query=="bilanciamento commerciale" and hits
    assert hits[0].page==1 and "Bilanciamento commerciale" in hits[0].evidence
    assert not app.get("file_uploader") and not any(b.label=="Salva riferimento" for b in app.button)
    submit(app,"corrispettivo di sbilanciamento")
    assert not app.exception and calls==[1]
    assert app.session_state[desk.STATE]["library_search_result"][1][0].page==2
    assert next(widget for widget in app.get("button_group") if widget.key==desk.LIBRARY_TOPIC).value is None


def test_read_button_renders_original_without_another_open_action(library,monkeypatch):
    rendered=[]
    monkeypatch.setattr(desk,"_preview",lambda source,page,label:rendered.append((source.name,page)))
    app=AppTest.from_string(SCRIPT).run()
    app.button(key="library_read_rete.pdf").click().run()
    assert not app.exception and rendered==[("rete.pdf",1)]
    app.number_input[0].set_value(2).run()
    assert rendered[-1]==("rete.pdf",2)
    next(b for b in app.button if b.label=="Tutti i documenti").click().run()
    assert not app.exception and app.button(key="library_read_rete.pdf")


def test_changed_edition_drops_old_search_and_preview(library):
    app=AppTest.from_string(SCRIPT).run()
    topic(app,"Garanzie")
    before=app.session_state[desk.STATE]
    assert before["library_search_result"][1]
    before["library_search_preview"]=("old.pdf",1)
    (library/"rete.pdf").write_bytes(pdf("Contenuto completamente diverso senza le parole richieste."))
    app.run()
    after=app.session_state[desk.STATE]
    assert not app.exception and after["identity"]!=before["identity"]
    assert not after["library_search_result"][1] and "library_search_preview" not in after


def test_library_never_indexes_personal_or_server_private_pdfs(library,monkeypatch,tmp_path):
    private=tmp_path/"private";private.mkdir()
    (private/"privato.pdf").write_bytes(pdf("PRIVATE_ONLY confidential material."))
    monkeypatch.setenv("GASOPS_PDF_DIR",str(private))
    monkeypatch.setattr(desk,"document_directory",lambda *args:pytest.fail("Visitor must use public folder"))
    app=AppTest.from_string(SCRIPT)
    app.session_state[desk.SCOPE]="I miei PDF"
    app.session_state[desk.VISITOR_UPLOADS]=(("personale.pdf",pdf("PRIVATE_ONLY personal material.")),)
    app.run()
    submit(app,"PRIVATE_ONLY")
    assert not app.exception
    cached=app.session_state[desk.STATE]
    assert {source.name for source in cached["docs"].documents.values()}=={"rete.pdf"}
    assert not cached["library_search_result"][1]
    assert app.session_state[desk.VISITOR_UPLOADS][0][0]=="personale.pdf"


def test_remote_failure_retains_only_same_configuration_public_copy(library,monkeypatch):
    config=ArchiveConfig("https://fixture.supabase.co","sb_publishable_fixture")
    monkeypatch.setattr(desk,"_archive_config",lambda:config)
    failed=[False];raw=pdf("Terminale. Servizio di rigassificazione.")
    def remote(*args):
        if failed[0]:raise ArchiveError("Archivio remoto non disponibile.")
        return (("terminale.pdf",raw),)
    monkeypatch.setattr(desk,"_read_remote",remote)
    app=AppTest.from_string(SCRIPT).run()
    topic(app,"Rigassificazione")
    assert not app.exception and app.session_state[desk.STATE]["library_search_result"][1]
    failed[0]=True
    app.run()
    assert not app.exception and app.session_state[desk.STATE]["library_search_result"][1]
    assert any("Ultima copia" in warning.value for warning in app.warning)
    other=ArchiveConfig("https://other.supabase.co","sb_publishable_other")
    monkeypatch.setattr(desk,"_archive_config",lambda:other)
    app.run()
    assert not app.exception and not app.session_state[desk.STATE]["library_search_result"][1]


def test_full_tools_and_return_preserve_existing_public_index(library,monkeypatch):
    monkeypatch.setattr(desk,"document_directory",lambda root:(library,True))
    app=AppTest.from_string(SCRIPT).run()
    topic(app,"Bilanciamento")
    identity=app.session_state[desk.STATE]["identity"]
    app.button(key="library_open_tools").click().run()
    assert not app.exception and app.radio(key="desk_mode").value=="Cerca"
    assert app.session_state[desk.STATE]["identity"]==identity
    app.button(key="library_return").click().run()
    assert not app.exception and not app.radio and not app.get("file_uploader")
    assert app.session_state[desk.STATE]["identity"]==identity
