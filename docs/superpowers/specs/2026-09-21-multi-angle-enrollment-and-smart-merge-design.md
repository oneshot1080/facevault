# Multi-Angle Face Enrollment & Smart Merge Suggestions Design

**Date:** 2026-09-21  
**Status:** Approved  
**Topic:** Architectural upgrade to eliminate manual cluster merging by introducing multi-angle face enrollment (anchor templates) and 1-click tiered smart merge suggestions.

---

## 1. Context & Motivation

In production usage of FaceVault, users experienced high manual effort in the Identity Manager:
- Real-world "in-the-wild" photos vary widely in pose (yaw/pitch), resolution, and lighting.
- To prevent false positive merges (unforgivable in family photo libraries), FaceVault enforces strict clustering thresholds (`distance <= 0.35`).
- Consequently, a single individual often fragments into 5–10 subclusters across angles (e.g. frontal, half-profile left, half-profile right, glasses vs no glasses).
- By contrast, enterprise time-attendance systems achieve near-instantaneous high-recall recognition by leveraging **Closed-Set Enrollment Templates**: 1–5 controlled anchor images of the person registered upfront.

This design introduces:
1. **Multi-Angle Face Enrollment (`POST /persons/enroll`)**: Register or update a person with 1–5 anchor images (from local files or existing library faces).
2. **Anchor Exemplar Protection**: Enrolled templates are protected as permanent exemplars within the person's primary subcluster.
3. **Vectorized Tiered Retroactive Matcher**: Instant BLAS matrix scan across all unassigned subclusters upon enrollment:
   - **Tier 1 (`distance <= 0.35`)**: Fully automatic merge into the person.
   - **Tier 2 (`0.35 < distance <= 0.45`)**: Smart merge suggestions staged for 1-click user review.
   - **Tier 3 (`distance > 0.45`)**: Preserved as distinct individuals.
4. **1-Click Smart Merge UI**: Direct approval / dismissal cards in Staging and Persons views.

---

## 2. Architecture & Data Flow

```mermaid
flowchart TD
    subgraph Enrollment ["1. Multi-Sample Enrollment"]
        A["User Input:<br>• Person Name<br>• 1-5 Local Files OR<br>• Existing Library Faces"] --> B["EnrollmentService"]
        B --> C["Extract / Load Face Embeddings"]
        C --> D["Compute Normalized Centroid"]
        D --> E["Create / Update Subcluster<br>Anchor Exemplars (Protected)"]
    end

    subgraph RetroactiveScan ["2. Vectorized Tiered Scan"]
        E --> F["Trigger Background Retroactive Scan"]
        F --> G["Matrix Multiply:<br>E_Person (M x 512) × E_Candidates^T (512 x N)"]
        G --> H["Compute Min Cosine Distance (d_min)"]
        
        H --> I{"d_min <= 0.35"}
        I -- "Yes" --> J["Tier 1: Auto-Merge<br>• Reassign Subcluster to Person<br>• Relink Photos & File Allocation<br>• EventLog record"]
        
        I -- "No" --> K{"0.35 < d_min <= 0.45"}
        K -- "Yes" --> L["Tier 2: Stage Merge Suggestion<br>• Insert into staging_items<br>• type: 'merge_suggestion'<br>• review_state: 'pending'"]
        
        K -- "No" --> M["Tier 3: Discard / Leave Unchanged"]
    end

    subgraph SmartMergeUI ["3. 1-Click Smart Merge UI"]
        L --> N["GET /staging?filterType=merge_suggestion"]
        N --> O["UI Suggestion Card:<br>[Person Photo] ◄─ % Match ─► [Cluster Face]"]
        O --> P1["POST /staging/{id}/approve (1-Click Merge)"]
        O --> P2["POST /staging/{id}/dismiss (Dismiss)"]
        O --> P3["POST /staging/approve-all (Batch Merge)"]
    end
```

---

## 3. Detailed Component Specifications

### 3.1 Data Model Integration

Zero database schema migrations required. Existing tables are leveraged:

1. **`subclusters`**:
   - `exemplar_face_ids`: JSON array containing face IDs. Enrolled face IDs are designated as anchor exemplars and protected from pruning in future updates.
   - `centroid_vector`: 512-dimensional float32 vector, L2-normalized average of all anchor embeddings.
2. **`staging_items`**:
   - `item_type`: `"merge_suggestion"`
   - `subcluster_id`: ID of the candidate unassigned subcluster.
   - `representative_face_id`: Exemplar face ID for preview thumbnail rendering.
   - `review_state`: `"pending"` | `"approved"` | `"dismissed"`.
   - `payload_json`:
     ```json
     {
       "target_person_id": 12,
       "target_person_name": "Nguyễn Văn A",
       "distance": 0.392,
       "similarity_percentage": 81.6,
       "member_count": 5,
       "reason": "tiered_retroactive_match"
     }
     ```

### 3.2 HTTP API Contracts

#### `POST /persons/enroll`
Registers a new Person with multiple anchor samples.
- **Request Body:**
  ```json
  {
    "name": "Nguyễn Văn A",
    "samplePaths": ["C:\\path\\to\\front.jpg", "C:\\path\\to\\profile.jpg"],
    "faceIds": [1402, 1485]
  }
  ```
- **Response (201 Created):**
  ```json
  {
    "success": true,
    "personId": 12,
    "displayName": "Nguyễn Văn A",
    "samplesEnrolled": 4,
    "primarySubclusterId": 88,
    "retroOperationId": "38e795d2-daf9-4971-a049-9c155245c4eb"
  }
  ```

#### `POST /persons/{id}/enroll`
Appends additional anchor samples to an existing Person.
- **Request Body:**
  ```json
  {
    "samplePaths": ["C:\\path\\to\\glasses.jpg"],
    "faceIds": []
  }
  ```
- **Response (200 OK):**
  ```json
  {
    "success": true,
    "personId": 12,
    "samplesEnrolled": 1,
    "retroOperationId": "..."
  }
  ```

#### `GET /staging?filterType=merge_suggestion`
Retrieves pending merge suggestions.
- **Response (200 OK):**
  ```json
  {
    "items": [
      {
        "stagingId": 45,
        "itemType": "merge_suggestion",
        "subclusterId": 105,
        "representativeFaceId": 320,
        "reviewState": "pending",
        "payload": {
          "targetPersonId": 12,
          "targetPersonName": "Nguyễn Văn A",
          "distance": 0.388,
          "similarityPercentage": 82.1,
          "memberCount": 4
        }
      }
    ],
    "total": 1
  }
  ```

#### `POST /staging/{id}/approve`
Approves a merge suggestion, immediately assigning the subcluster and its photos to the target Person.

#### `POST /staging/{id}/dismiss`
Dismisses a suggestion without changing the subcluster.

#### `POST /staging/approve-all`
Approves all pending `merge_suggestion` items in a single atomic transaction.

---

## 4. Retroactive Matcher Engine Algorithms

### Vectorized Candidate Scoring
Given $M$ anchor embeddings for the Person $P$ ($E_P \in \mathbb{R}^{M \times 512}$) and $N$ candidate subclusters $C_1, \dots, C_N$, each represented by its centroid and up to 16 exemplars ($E_C \in \mathbb{R}^{K \times 512}$ where $K = \sum_i |C_i|$):
1. Compute full dot product: $S = E_P E_C^T$.
2. Compute pair-wise minimum distance:
   $$\text{dist}(P, C_i) = 1.0 - \max_{j \in C_i, m \in P} S_{m, j}$$
3. Bucket each $C_i$:
   - If $\text{dist} \le 0.35$: Dispatch Tier 1 Auto-Merge.
   - If $0.35 < \text{dist} \le 0.45$: Dispatch Tier 2 Stage Suggestion.
   - Else: Ignore.

---

## 5. Testing & Validation Strategy

1. **Unit Tests**:
   - `backend/tests/test_enrollment_service.py`: Verify Person creation with external paths, existing face IDs, mixed inputs, invalid inputs, anchor protection.
   - `backend/tests/test_retroactive_matcher.py`: Verify matrix calculations, Tier 1 auto-merges, Tier 2 suggestions, Tier 3 ignores.
   - `backend/tests/test_smart_merge_staging.py`: Verify approve, dismiss, and approve-all actions, ensuring DB state and file allocations update accurately.
2. **HTTP Acceptance Tests**:
   - `backend/tests/test_http_enrollment.py`: Contract tests for `/persons/enroll`, `/persons/{id}/enroll`, `/staging?filterType=merge_suggestion`, `/staging/{id}/approve`.
3. **Full Regression**:
   - Verify all 266 existing tests continue to pass without regressions.
