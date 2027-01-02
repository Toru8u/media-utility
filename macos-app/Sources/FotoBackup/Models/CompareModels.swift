import Foundation

struct CompareReport: Codable, Equatable {
    let version: String
    let mode: String
    let srcDir: String
    let destDir: String
    let summary: CompareSummary
    let newFiles: [CompareNewFile]
    let alreadyPresentFiles: [ComparePresentFile]
    let sourceDuplicateFiles: [CompareSourceDuplicate]
    let relocatedFiles: [CompareRelocatedFile]
    let onlyInBackupFiles: [CompareOnlyInBackupFile]

    enum CodingKeys: String, CodingKey {
        case version
        case mode
        case srcDir = "src_dir"
        case destDir = "dest_dir"
        case summary
        case newFiles = "new_files"
        case alreadyPresentFiles = "already_present_files"
        case sourceDuplicateFiles = "source_duplicate_files"
        case relocatedFiles = "relocated_files"
        case onlyInBackupFiles = "only_in_backup_files"
    }

    init(
        version: String,
        mode: String = "one_way",
        srcDir: String,
        destDir: String,
        summary: CompareSummary,
        newFiles: [CompareNewFile],
        alreadyPresentFiles: [ComparePresentFile],
        sourceDuplicateFiles: [CompareSourceDuplicate],
        relocatedFiles: [CompareRelocatedFile] = [],
        onlyInBackupFiles: [CompareOnlyInBackupFile] = []
    ) {
        self.version = version
        self.mode = mode
        self.srcDir = srcDir
        self.destDir = destDir
        self.summary = summary
        self.newFiles = newFiles
        self.alreadyPresentFiles = alreadyPresentFiles
        self.sourceDuplicateFiles = sourceDuplicateFiles
        self.relocatedFiles = relocatedFiles
        self.onlyInBackupFiles = onlyInBackupFiles
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        version = try c.decode(String.self, forKey: .version)
        mode = try c.decodeIfPresent(String.self, forKey: .mode) ?? "one_way"
        srcDir = try c.decode(String.self, forKey: .srcDir)
        destDir = try c.decode(String.self, forKey: .destDir)
        summary = try c.decode(CompareSummary.self, forKey: .summary)
        newFiles = try c.decodeIfPresent([CompareNewFile].self, forKey: .newFiles) ?? []
        alreadyPresentFiles = try c.decodeIfPresent([ComparePresentFile].self, forKey: .alreadyPresentFiles) ?? []
        sourceDuplicateFiles = try c.decodeIfPresent([CompareSourceDuplicate].self, forKey: .sourceDuplicateFiles) ?? []
        relocatedFiles = try c.decodeIfPresent([CompareRelocatedFile].self, forKey: .relocatedFiles) ?? []
        onlyInBackupFiles = try c.decodeIfPresent([CompareOnlyInBackupFile].self, forKey: .onlyInBackupFiles) ?? []
    }
}

struct CompareSummary: Codable, Equatable {
    let sourceTotal: Int
    let alreadyPresent: Int
    let newCount: Int
    let sourceDuplicates: Int
    let newTotalBytes: Int64
    let identicalSamePath: Int
    let relocatedCount: Int
    let onlyInBackupCount: Int
    let onlyInBackupBytes: Int64
    let cacheHits: Int
    let cacheMisses: Int

    enum CodingKeys: String, CodingKey {
        case sourceTotal = "source_total"
        case alreadyPresent = "already_present"
        case newCount = "new_count"
        case sourceDuplicates = "source_duplicates"
        case newTotalBytes = "new_total_bytes"
        case identicalSamePath = "identical_same_path"
        case relocatedCount = "relocated_count"
        case onlyInBackupCount = "only_in_backup_count"
        case onlyInBackupBytes = "only_in_backup_bytes"
        case cacheHits = "cache_hits"
        case cacheMisses = "cache_misses"
    }

    init(
        sourceTotal: Int,
        alreadyPresent: Int,
        newCount: Int,
        sourceDuplicates: Int,
        newTotalBytes: Int64,
        identicalSamePath: Int = 0,
        relocatedCount: Int = 0,
        onlyInBackupCount: Int = 0,
        onlyInBackupBytes: Int64 = 0,
        cacheHits: Int = 0,
        cacheMisses: Int = 0
    ) {
        self.sourceTotal = sourceTotal
        self.alreadyPresent = alreadyPresent
        self.newCount = newCount
        self.sourceDuplicates = sourceDuplicates
        self.newTotalBytes = newTotalBytes
        self.identicalSamePath = identicalSamePath
        self.relocatedCount = relocatedCount
        self.onlyInBackupCount = onlyInBackupCount
        self.onlyInBackupBytes = onlyInBackupBytes
        self.cacheHits = cacheHits
        self.cacheMisses = cacheMisses
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        sourceTotal = try c.decode(Int.self, forKey: .sourceTotal)
        alreadyPresent = try c.decode(Int.self, forKey: .alreadyPresent)
        newCount = try c.decode(Int.self, forKey: .newCount)
        sourceDuplicates = try c.decode(Int.self, forKey: .sourceDuplicates)
        newTotalBytes = try c.decode(Int64.self, forKey: .newTotalBytes)
        identicalSamePath = try c.decodeIfPresent(Int.self, forKey: .identicalSamePath) ?? 0
        relocatedCount = try c.decodeIfPresent(Int.self, forKey: .relocatedCount) ?? 0
        onlyInBackupCount = try c.decodeIfPresent(Int.self, forKey: .onlyInBackupCount) ?? 0
        onlyInBackupBytes = try c.decodeIfPresent(Int64.self, forKey: .onlyInBackupBytes) ?? 0
        cacheHits = try c.decodeIfPresent(Int.self, forKey: .cacheHits) ?? 0
        cacheMisses = try c.decodeIfPresent(Int.self, forKey: .cacheMisses) ?? 0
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

struct CompareRelocatedFile: Codable, Equatable, Identifiable {
    let masterRelPath: String
    let backupRelPath: String
    let backupAbsPath: String
    let targetBackupRelPath: String
    let sizeBytes: Int64
    let targetOccupied: Bool

    var id: String { masterRelPath }

    enum CodingKeys: String, CodingKey {
        case masterRelPath = "master_rel_path"
        case backupRelPath = "backup_rel_path"
        case backupAbsPath = "backup_abs_path"
        case targetBackupRelPath = "target_backup_rel_path"
        case sizeBytes = "size_bytes"
        case targetOccupied = "target_occupied"
    }
}

struct CompareOnlyInBackupFile: Codable, Equatable, Identifiable {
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

enum ByteFormatting {
    static func string(from bytes: Int64) -> String {
        let formatter = ByteCountFormatter()
        formatter.countStyle = .file
        return formatter.string(fromByteCount: bytes)
    }
}
