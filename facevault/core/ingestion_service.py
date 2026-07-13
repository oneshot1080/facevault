import hashlib
from facevault.core.uow import UnitOfWork
from facevault.db.models import Photo

class IngestionService:
    def __init__(self, uow: UnitOfWork):
        self.uow = uow

    def _hash_file(self, file_path: str) -> str:
        h = hashlib.sha256()
        with open(file_path, 'rb') as f:
            while chunk := f.read(8192):
                h.update(chunk)
        return h.hexdigest()

    def ingest_file(self, file_path: str, batch_id: str = None):
        file_hash = self._hash_file(file_path)
        
        with self.uow:
            # Check for duplicate
            existing = self.uow.session.query(Photo).filter_by(file_hash=file_hash).first()
            if existing:
                return None
                
            photo = Photo(
                file_path=file_path,
                file_hash=file_hash,
                import_batch_id=batch_id,
                status="active"
            )
            self.uow.session.add(photo)
            self.uow.commit()
            
            return photo
