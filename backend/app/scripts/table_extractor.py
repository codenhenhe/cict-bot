from app.services.ingestion.table_parser import extract_curriculum_dataframe


def extract_curriculum(pdf_path: str):
    return extract_curriculum_dataframe(pdf_path)
