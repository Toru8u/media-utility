import Foundation

struct CompareReport: Codable, Equatable {
    let version: String
    let srcDir: String
    let destDir: String
    let summary: CompareSummary
    let newFiles: [CompareNewFile]
    let alreadyPresentFiles: [ComparePresentFile]
    let sourceDuplicateFiles: [CompareSourceDuplicate]

    enum CodingKeys: String, CodingKey {
        case version
        case srcDir = "src_dir"
        case destDir = "dest_dir"
        case summary
        case newFiles = "new_files"
        case alreadyPresentFiles = "already_present_files"
        case sourceDuplicateFiles = "source_duplicate_files"
    }
}

struct CompareSummary: Codable, Equatable {
    let sourceTotal: Int
    let alreadyPresent: Int
    let newCount: Int
    let sourceDuplicates: Int
    let newTotalBytes: Int64

    enum CodingKeys: String, CodingKey {
        case sourceTotal = "source_total"
        case alreadyPresent = "already_present"
        case newCount = "new_count"
        case sourceDuplicates = "source_duplicates"
        case newTotalBytes = "new_total_bytes"
    }
}

struct CompareNewFile: Codable, Equatable, Identifiable {
    let relPath: String
    let absPath: String
    let proposedRelPath: String
    let sizeBytes: Int64
    let nameCollision: Bool

    var id: String { relPath }

    enum CodingKeys: String, CodingKey {
        case relPath = "rel_path"
        case absPath = "abs_path"
        case proposedRelPath = "proposed_rel_path"
        case sizeBytes = "size_bytes"
        case nameCollision = "name_collision"
    }
}

struct ComparePresentFile: Codable, Equatable, Identifiable {
    let relPath: String
    let matchedDestRelPath: String
    let sizeBytes: Int64

    var id: String { relPath }

    enum CodingKeys: String, CodingKey {
        case relPath = "rel_path"
        case matchedDestRelPath = "matched_dest_rel_path"
        case sizeBytes = "size_bytes"
    }
}

struct CompareSourceDuplicate: Codable, Equatable, Identifiable {
    let relPath: String
    let duplicateOfRelPath: String
    let sizeBytes: Int64

    var id: String { relPath }

    enum CodingKeys: String, CodingKey {
        case relPath = "rel_path"
        case duplicateOfRelPath = "duplicate_of_rel_path"
        case sizeBytes = "size_bytes"
    }
}

enum ByteFormatting {
    static func string(from bytes: Int64) -> String {
        let formatter = ByteCountFormatter()
        formatter.countStyle = .file
        return formatter.string(fromByteCount: bytes)
    }
}
