"""
Multimodal Ingest - Phase 4
Extract information from images, PDFs, and other files

Phase 4 of Memory Enhancement Project
"""
import frappe
from raven_ai_agent.api.app_log import app_logger  # TASKS-490 A1
import base64
import requests
from typing import Dict, List, Optional
from io import BytesIO


class MultimodalIngest:
    """
    Handle multimodal memory ingestion
    Supports: Images (PNG, JPG, GIF, WEBP), PDF, Audio, Video
    """
    
    SUPPORTED_TYPES = {
        # Images
        'image/png': 'image',
        'image/jpeg': 'image', 
        'image/gif': 'image',
        'image/webp': 'image',
        # Documents
        'application/pdf': 'pdf',
        # Audio
        'audio/mpeg': 'audio',
        'audio/wav': 'audio',
        'audio/ogg': 'audio',
        # Video
        'video/mp4': 'video',
        'video/webm': 'video',
    }
    
    def __init__(self, user: str = None, settings: dict = None):
        self.user = user
        # TASKS-475 G.1: no SDK client is built here any more. The provider
        # calls go through llm_call.call_llm with AI Agent Settings as set.
        self.client = None
        self.settings = settings
        self.error_ref = None
        self.switched_off = False
        if self.settings is None:
            self._init_client()

    def _init_client(self):
        """AI Agent Settings, after its switch (TASKS-475 G.1).

        ``enabled`` is read first: off, nothing else is read and every ingest
        answers that the agent is off. On, the settings are read strictly
        (``ai_settings.load_settings``): the providers as set, their secrets
        only. The old ``api_key``/``base_url`` fields, the environment and
        site config are never read. Settings that cannot be read: one Error
        Log row (E.4) and every ingest answers with its ref.
        """
        from raven_ai_agent.api import ai_settings

        try:
            if not ai_settings.is_enabled():
                self.switched_off = True
                return
            self.settings = ai_settings.load_settings()
        except ai_settings.AISettingsUnavailable as exc:
            self.error_ref = ai_settings.report_settings_failure(exc)

    def _not_ready(self) -> Optional[Dict]:
        """None when the provider may be asked; otherwise the answer."""
        from raven_ai_agent.api import ai_settings

        if self.settings:
            return None
        if self.error_ref:
            return {
                "error": ai_settings.settings_unreadable_reply(self.error_ref),
                "error_ref": self.error_ref,
            }
        return {"error": ai_settings.AGENT_DISABLED_REPLY}

    def _llm(self, messages: List[Dict], max_tokens: int) -> Dict:
        """One provider call through call_llm; {"text": ...} or {"error": ...}.

        A provider failure has already written its Error Log row (E.5); the
        answer carries the bilingual sentence and the row's ref, never the
        provider's own message.
        """
        from raven_ai_agent.api import llm_call

        try:
            text, _used = llm_call.call_llm(
                self.settings, messages, max_tokens=max_tokens, temperature=0.3
            )
        except llm_call.ProviderCallFailed as exc:
            return {"error": llm_call.provider_failed_reply(exc), "error_ref": exc.ref}
        return {"text": text}
    
    def ingest_file(self, file_data: str, file_type: str, content: str = None) -> Dict:
        """
        Main entry point for file ingestion
        
        Args:
            file_data: Base64 encoded file content or URL
            file_type: MIME type of the file
            content: Optional text description/context
        
        Returns:
            Dict with extracted text, entities, topics, summary
        """
        not_ready = self._not_ready()  # TASKS-475 G.1: off reads and sends nothing
        if not_ready is not None:
            return not_ready

        category = self.SUPPORTED_TYPES.get(file_type, 'unknown')
        
        if category == 'unknown':
            return {"error": f"Unsupported file type: {file_type}"}
        
        if category == 'image':
            return self._process_image(file_data, content)
        elif category == 'pdf':
            return self._process_pdf(file_data, content)
        elif category == 'audio':
            return self._process_audio(file_data, content)
        elif category == 'video':
            return self._process_video(file_data, content)
        
        return {"error": "Processing failed"}
    
    def _process_image(self, image_data: str, context: str = None) -> Dict:
        """Process image using vision-capable LLM"""
        not_ready = self._not_ready()
        if not_ready is not None:
            return not_ready
        
        # Determine if image_data is URL or base64
        if image_data.startswith('http'):
            image_url = image_data
        else:
            image_url = f"data:image/jpeg;base64,{image_data}"
        
        prompt = f"""Analyze this image and extract:
1. A brief description of what's in the image
2. Any text visible in the image (OCR)
3. Key entities (people, places, objects)
4. Relevant topics/themes

Context: {context or 'No additional context'}

Respond with JSON:
{{
    "description": "<brief description>",
    "extracted_text": "<any text from image>",
    "entities": "<comma-separated entities>",
    "topics": "<comma-separated topics>",
    "summary": "<2-3 sentence summary>"
}}"""
        
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_url}}
                ]
            }
        ]
        out = self._llm(messages, max_tokens=1000)  # TASKS-475 G.1
        if "error" in out:
            return out
        return self._parse_json_response(out["text"])
    
    def _process_pdf(self, pdf_url: str, context: str = None) -> Dict:
        """Process PDF document - tries multiple methods"""
        
        # Method 1: Try via Frappe file system (for private files)
        result = self._process_pdf_frappe(pdf_url)
        if "error" not in result or "not initialized" not in result.get("error", ""):
            return result
        
        # Method 2: Try direct URL with auth
        return self._process_pdf_url(pdf_url, context)
    
    def _process_pdf_frappe(self, file_url: str) -> Dict:
        """Process PDF using Frappe's file system"""
        import io
        
        prompt = f"""Extract from this PDF: PO number, customer, date, items with qty/prices, total, address.
Respond with JSON: {{"po_number": "", "customer": "", "date": "", "items": [], "total": 0, "address": "", "summary": ""}}"""
        
        try:
            # Extract filename from URL
            filename = file_url
            if "/private/files/" in file_url:
                filename = file_url.split("/private/files/")[-1]
            elif "/files/" in file_url:
                filename = file_url.split("/files/")[-1]
            
            # Get file doc
            file_doc = frappe.get_doc("File", {"file_url": f"/private/files/{filename}"})
            
            # Get content
            content = file_doc.get_content()
            
            # Try PyMuPDF
            try:
                import fitz
                doc = fitz.open(stream=content, filetype="pdf")
                text = ""
                for page in doc:
                    text += page.get_text()
                doc.close()
                
                if text.strip():
                    return self._extract_from_text(text, prompt)
            except ImportError:
                pass
            
            # Fallback to pypdf
            try:
                from pypdf import PdfReader
                reader = PdfReader(io.BytesIO(content))
                text = ""
                for page in reader.pages:
                    text += page.extract_text() or ""
                
                if text.strip():
                    return self._extract_from_text(text, prompt)
            except:
                pass
            
            return {"error": "PDF extraction failed"}
            
        except Exception as e:
            return {"error": f"Frappe file error: {str(e)}"}
    
    def _process_pdf_url(self, pdf_url: str, context: str = None) -> Dict:
        """Process PDF from URL"""
        import requests
        import io
        
        prompt = f"""Extract from PDF: PO number, customer, date, items with qty/prices, total, address.
Respond with JSON: {{"po_number": "", "customer": "", "date": "", "items": [], "total": 0, "address": "", "summary": ""}}"""
        
        try:
            # Try to get file - first without auth
            response = requests.get(pdf_url, timeout=30)
            
            # Check if we got HTML instead of PDF
            if response.content.startswith(b'<!') or b'<!doc' in response.content[:100]:
                return {"error": "PDF URL requires authentication - use Frappe file path"}
            
            # Try PyMuPDF
            try:
                import fitz
                doc = fitz.open(stream=response.content, filetype="pdf")
                text = ""
                for page in doc:
                    text += page.get_text()
                doc.close()
                
                if text.strip():
                    return self._extract_from_text(text, prompt)
            except ImportError:
                pass
            
            # Fallback to pypdf
            try:
                from pypdf import PdfReader
                reader = PdfReader(io.BytesIO(response.content))
                text = ""
                for page in reader.pages:
                    text += page.extract_text() or ""
                
                if text.strip():
                    return self._extract_from_text(text, prompt)
            except:
                pass
            
            return {"error": "Could not extract PDF text"}
            
        except Exception as e:
            return {"error": f"PDF URL error: {str(e)}"}
    
    def _extract_from_text(self, text: str, prompt: str) -> Dict:
        """Extract structured data from text using LLM"""
        not_ready = self._not_ready()
        if not_ready is not None:
            return not_ready
        
        # Truncate text if too long
        max_chars = 8000
        if len(text) > max_chars:
            text = text[:max_chars] + "... [truncated]"
        
        full_prompt = f"""Document content:
{text}

{prompt}"""
        
        messages = [
            {"role": "system", "content": "You extract structured data from documents. Always respond with valid JSON."},
            {"role": "user", "content": full_prompt}
        ]
        out = self._llm(messages, max_tokens=1500)  # TASKS-475 G.1
        if "error" in out:
            return out
        return self._parse_json_response(out["text"])
    
    def _process_audio(self, audio_data: str, context: str = None) -> Dict:
        """Process audio file (transcription)"""
        return {
            "status": "Audio processing requires Whisper API integration",
            "suggestion": "Use OpenAI Whisper for transcription"
        }
    
    def _process_video(self, video_data: str, context: str = None) -> Dict:
        """Process video file"""
        return {
            "status": "Video processing requires frame extraction + vision",
            "suggestion": "Extract key frames and process as images"
        }
    
    def _parse_json_response(self, response_text: str) -> Dict:
        """Parse JSON from LLM response"""
        import json
        try:
            json_start = response_text.find('{')
            json_end = response_text.rfind('}') + 1
            if json_start >= 0 and json_end > json_start:
                return json.loads(response_text[json_start:json_end])
        except json.JSONDecodeError:
            pass
        return {"raw_response": response_text}
    
    def store_multimodal_memory(self, file_data: str, file_type: str, 
                                content: str = None, importance: str = "Normal") -> str:
        """
        Store extracted information as a memory
        
        Returns: memory name
        """
        result = self.ingest_file(file_data, file_type, content)
        
        if "error" in result:
            app_logger().error("Multimodal ingest failed")  # TASKS-490 A1: no error text
            return None
        
        # Build memory content
        memory_content = []
        if result.get("description"):
            memory_content.append(f"Description: {result['description']}")
        if result.get("extracted_text"):
            memory_content.append(f"Text: {result['extracted_text']}")
        if result.get("summary"):
            memory_content.append(f"Summary: {result['summary']}")
        
        full_content = "\n".join(memory_content)
        
        doc = frappe.get_doc({
            "doctype": "AI Memory",
            "user": self.user,
            "content": full_content,
            "importance": importance,
            "importance_score": 0.5,
            "entities": result.get("entities", ""),
            "topics": result.get("topics", ""),
            "memory_type": "Fact",
            "source": f"Multimedia ({file_type})"
        })
        doc.insert(ignore_permissions=True)
        frappe.db.commit()
        
        return doc.name


def ingest_file_via_api(file_content: str, file_type: str, user: str, 
                        content: str = None) -> Dict:
    """
    API function for file ingestion
    """
    ingest = MultimodalIngest(user=user)
    result = ingest.ingest_file(file_content, file_type, content)
    
    if "error" not in result:
        memory_name = ingest.store_multimodal_memory(file_content, file_type, content)
        result["memory_name"] = memory_name
    
    return result
