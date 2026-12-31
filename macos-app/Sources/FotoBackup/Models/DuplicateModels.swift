import Foundation

enum DuplicateRemovalAction: String, CaseIterable, Identifiable {
    case trash
    case quarantine
    case delete

    var id: String { rawValue }

    var label: String {
        switch self {
        case .trash:
            return "Papierkorb (NAS → Quarantäne)"
        case .quarantine:
            return "Quarantäne (_Duplikate_Archiv)"
        case .delete:
            return "Endgültig löschen"
        }
    }

    var shortDescription: String {
        switch self {
        case .trash:
            return "in den macOS-Papierkorb (auf NAS/externen Platten automatisch nach _Duplikate_Archiv/)"
        case .quarantine:
            return "in den Ordner _Duplikate_Archiv/ innerhalb des gescannten Verzeichnisses"
        case .delete:
            return "ENDGÜLTIG und unwiderruflich"
        }
    }
}

struct DuplicateReport: Codable, Equatable {
    let version: String
    let rootDir: String
    let summary: DuplicateSummary
    let groups: [DuplicateGroup]

    enum CodingKeys: String, CodingKey {
        case version
        case rootDir = "root_dir"
        case summary
        case groups
    }
}

struct DuplicateSummary: Codable, Equatable {
    let totalFiles: Int
    let duplicateGroups: Int
    let removableFiles: Int
    let reclaimableBytes: Int64

    enum CodingKeys: String, CodingKey {
        case totalFiles = "total_files"
        case duplicateGroups = "duplicate_groups"
        case removableFiles = "removable_files"
        case reclaimableBytes = "reclaimable_bytes"
    }
}

struct DuplicateGroup: Codable, Equatable, Identifiable {
    let groupId: Int
    let sha256: String
    let sizeBytes: Int64
    let expectedDate: String?
    let recommendedKeepRelPath: String
    let recommendationReason: String
    let files: [DuplicateFileEntry]

    var id: Int { groupId }

    enum CodingKeys: String, CodingKey {
        case groupId = "group_id"
        case sha256
        case sizeBytes = "size_bytes"
        case expectedDate = "expected_date"
        case recommendedKeepRelPath = "recommended_keep_rel_path"
        case recommendationReason = "recommendation_reason"
        case files
    }
}

struct DuplicateFileEntry: Codable, Equatable, Identifiable {
    let relPath: String
    let absPath: String
    let sizeBytes: Int64
    let inExpectedDateFolder: Bool
    let hasTimestampPrefix: Bool
    let hasCopySuffix: Bool
    let recommendedKeep: Bool

    var id: String { relPath }

    enum CodingKeys: String, CodingKey {
        case relPath = "rel_path"
        case absPath = "abs_path"
        case sizeBytes = "size_bytes"
        case inExpectedDateFolder = "in_expected_date_folder"
        case hasTimestampPrefix = "has_timestamp_prefix"
        case hasCopySuffix = "has_copy_suffix"
        case recommendedKeep = "recommended_keep"
    }
}
