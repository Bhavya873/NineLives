// A fixed set of threads that run one task per block, again and again. Starting a run
// allocates nothing.
#pragma once

#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <thread>
#include <vector>

namespace ninelives {

class ThreadPool {
public:
    // Runs `context`'s block number `block`. Must not throw.
    using Task = void (*)(void* context, std::size_t block) noexcept;

    // `blocks` must be at least 1. The caller of `run` takes block 0, so this starts
    // `blocks - 1` threads.
    explicit ThreadPool(std::size_t blocks);
    ~ThreadPool();
    ThreadPool(const ThreadPool&) = delete;
    ThreadPool& operator=(const ThreadPool&) = delete;

    std::size_t blocks() const { return threads_.size() + 1; }
    // Returns once every block has run. One caller at a time.
    void run(Task task, void* context);

private:
    void work(std::size_t block);
    void stop();

    std::mutex mutex_;
    std::condition_variable start_;
    std::condition_variable finished_;
    Task task_ = nullptr;
    void* context_ = nullptr;
    std::uint64_t round_ = 0;
    std::size_t busy_ = 0;
    bool stopping_ = false;
    std::vector<std::thread> threads_;
};

}  // namespace ninelives
